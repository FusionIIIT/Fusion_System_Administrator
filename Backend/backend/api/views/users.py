import csv
import datetime
import logging
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, router
from django.http import HttpResponse
from django.db.models import Max, Q
from django.db.models.functions import Upper
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAdminUser
from rest_framework import status
from rest_framework.views import APIView
from ..models import GlobalsDesignation, GlobalsHoldsdesignation, GlobalsModuleaccess, AuthUser, Batch, Student, GlobalsDepartmentinfo, Programme, GlobalsFaculty, Staff
from ..services.role_history import acting_as
from ..serializers import GlobalExtraInfoSerializer, GlobalsDesignationSerializer, GlobalsModuleaccessSerializer, AuthUserSerializer, GlobalsHoldsDesignationSerializer, StudentSerializer, GlobalsFacultySerializer, GlobalsDepartmentinfoSerializer, BatchSerializer, ProgrammeSerializer, StaffSerializer, ViewStudentsWithFiltersSerializer, ViewStaffWithFiltersSerializer, ViewFacultyWithFiltersSerializer
from io import StringIO
from ..services.users import create_password, generate_random_password, send_email, mail_to_user, configure_password_mail, add_user_extra_info, add_user_designation_info, add_student_info, send_account_credentials_email
from django.contrib.auth.hashers import make_password
from backend.settings import EMAIL_TEST_ARRAY
from django.conf import settings

logger = logging.getLogger(__name__)


@api_view(['POST'])
@permission_classes([IsAdminUser])
def reset_password(request):
    user_name = request.data.get('username')
    try:
        user = AuthUser.objects.annotate(username_upper=Upper('username')).get(username_upper=user_name.upper())
        new_password = generate_random_password()
        user.password = make_password(new_password)
        user.save()
        
        try:
            subject = "Your Fusion Portal Password Has Been Reset"
            message = (
                f"Dear {user.first_name.capitalize() or user.username},\n\n"
                "Your password on the Fusion ERP Portal has been reset by the System Administrator.\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                "  NEW CREDENTIALS\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"  Username : {user.username.upper()}\n"
                f"  Password : {new_password}\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                "Please log in and change your password immediately.\n\n"
                "Portal: http://fusion.iiitdmj.ac.in/\n\n"
                "If you did not request this reset, contact us at fusion@iiitdmj.ac.in\n\n"
                "Regards,\n"
                "System Administrator\n"
                "PDPM IIITDM Jabalpur"
            )
            send_email(subject=subject, message=message, from_email=settings.EMAIL_HOST_USER, recipient_list=[user.email])
        except Exception:
            logger.exception("Failed to send password reset email for user %s", user_name)

        # The plaintext password is delivered only to the user's registered
        # email, never in the response body. A failed email does not fail the
        # reset — the password has already been changed.
        return Response(
            {"message": "Password reset successfully. The new password has been emailed to the user."},
            status=status.HTTP_200_OK,
        )
    except AuthUser.DoesNotExist:
        return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

class _RollBack(Exception):
    """Carries an error response out of the transaction, so every row written
    before the failing step is rolled back with it."""

    def __init__(self, response):
        super().__init__()
        self.response = response


def _save_or_roll_back(serializer, table):
    if serializer.is_valid():
        return serializer.save()
    raise _RollBack(Response({
        "message": f"Error in adding user to {table} table",
        "data": serializer.errors,
    }, status=status.HTTP_400_BAD_REQUEST))


INSTITUTE_EMAIL_DOMAIN = "iiitdmj.ac.in"


def _email_problem(email):
    """Why `email` cannot be used for a new account, or None if it can.

    It must be a valid @iiitdmj.ac.in address (not a subdomain) that no other
    account already has; one mailbox belongs to one username."""
    try:
        validate_email(email)
    except ValidationError:
        return "Enter a valid email address."
    if email.rsplit("@", 1)[1] != INSTITUTE_EMAIL_DOMAIN:
        return f"Use an @{INSTITUTE_EMAIL_DOMAIN} address."
    holders = list(
        AuthUser.objects.filter(email__iexact=email).values_list("username", flat=True)[:3]
    )
    if holders:
        return f"{email} is already used by {', '.join(holders)}."
    return None


def _create_employee(data, user_type, operator=""):
    """Create a faculty or staff account and email its login credentials.

    The auth user, extra info, designation and faculty/staff rows are written in
    one transaction: a failure at any step leaves nothing behind, so the
    operator can correct the form and submit again. Only after the account
    exists are the credentials emailed to the address the operator gave, which
    must be an unused @iiitdmj.ac.in address. The password is never returned in
    the response.
    """
    is_staff_account = user_type == "staff"
    label = "Staff" if is_staff_account else "Faculty"
    profile_serializer_class = StaffSerializer if is_staff_account else GlobalsFacultySerializer

    required_fields = ["username", "first_name", "last_name", "sex", "designation", "email"]
    missing_fields = [
        field for field in required_fields
        if field not in data or not str(data[field]).strip()
    ]
    if missing_fields:
        return Response({
            "error": "Missing required fields.",
            "missing_fields": missing_fields
        }, status=status.HTTP_400_BAD_REQUEST)

    username = data['username'].strip().lower()
    email = str(data['email']).strip().lower()
    problem = _email_problem(email)
    if problem:
        return Response({
            "message": "Email not accepted",
            "data": {"email": [problem]},
        }, status=status.HTTP_400_BAD_REQUEST)
    user_password = create_password(data)
    auth_user_data = {
        "password": make_password(user_password),
        "username": username,
        "first_name": data['first_name'].lower().capitalize(),
        "last_name": data.get('last_name').lower().capitalize(),
        "email": email,
        "is_staff": is_staff_account,
        "is_superuser": False,
        "is_active": True,
        "date_joined": datetime.datetime.now().strftime("%Y-%m-%d"),
    }

    try:
        # acting_as is the transaction; it also tags the new role for role history.
        with acting_as(operator, using=router.db_for_write(AuthUser)):
            user = _save_or_roll_back(AuthUserSerializer(data=auth_user_data), "auth user")

            default_department = GlobalsDepartmentinfo.objects.get(name='CSE').id
            extra_info_data = {
                'id': username,
                'title': data.get('title') if data.get('title') else 'Mr.' if data['sex'][0].upper() == 'M' else 'Ms.',
                'sex': data['sex'][0].upper(),
                'date_of_birth': data.get("dob") if data.get("dob") else "2025-01-01",
                'user_status': "PRESENT",
                'address': data.get("address") if data.get("address") else "NA",
                'phone_no': data.get("phone") if data.get("phone") else 9999999999,
                'about_me': "NA",
                'user_type': user_type,
                'profile_picture': None,
                'date_modified': datetime.datetime.now().strftime("%Y-%m-%d"),
                'department': data.get("department") if data.get("department") else default_department,
                'user': user.id,
            }
            extra_info = _save_or_roll_back(
                GlobalExtraInfoSerializer(data=extra_info_data), "globals extra info"
            )

            holds_designation_data = {
                'designation': data.get('designation'),
                'user': user.id,
                'working': user.id,
            }
            _save_or_roll_back(
                GlobalsHoldsDesignationSerializer(data=holds_designation_data),
                "globals holds designation",
            )

            profile_data = {'id': extra_info.id}
            _save_or_roll_back(
                profile_serializer_class(data=profile_data), f"globals {user_type}"
            )
    except _RollBack as failure:
        return failure.response
    except IntegrityError:
        logger.exception("Could not create %s account %s", user_type, username)
        return Response({
            "message": f"Could not add {user_type} {username}: a record for this username already exists.",
        }, status=status.HTTP_400_BAD_REQUEST)

    email_sent = send_account_credentials_email(user, user_password, user_type)
    if email_sent:
        message = f"{label} added. Login credentials were emailed to {user.email}."
    else:
        message = (
            f"{label} added, but the credentials email to {user.email} could not be sent. "
            "Use Reset Password to email new credentials."
        )

    auth_user_data.pop("password", None)  # never expose the password hash in the response
    return Response({
        "message": message,
        "email_sent": email_sent,
        "email_sent_to": user.email,
        "auth_user_data": auth_user_data,
        "extra_info_user_data": extra_info_data,
        "holds_designation_user_data": holds_designation_data,
        f"globals_{user_type}_data": profile_data,
    }, status=status.HTTP_201_CREATED)


@api_view(['POST'])
@permission_classes([IsAdminUser])
def add_individual_staff(request):
    return _create_employee(request.data, "staff", request.user.username)


@api_view(['POST'])
@permission_classes([IsAdminUser])
def add_individual_faculty(request):
    return _create_employee(request.data, "faculty", request.user.username)


@api_view(['POST'])
@permission_classes([IsAdminUser])
def bulk_import_users(request):
    # CSV file headers:
    # 1 username
    # 2 first_name
    # 3 last_name
    # 4 sex
    # 5 category
    # 6 father_name
    # 7 mother_name
    # 8 batch
    # 9 programme
    # 10 title
    # 11 dob
    # 12 address
    # 13 phone_no
    # 14 department
    if 'file' not in request.FILES:
        return Response({"error": "No file provided."}, status=status.HTTP_400_BAD_REQUEST)
    
    file = request.FILES['file']
    if not file.name.endswith('.csv'):
        return Response({"error": "Please upload a valid CSV file."}, status=status.HTTP_400_BAD_REQUEST)

    file_data = file.read().decode('utf-8')
    csv_data = csv.reader(StringIO(file_data))
    
    headers = next(csv_data)
    created_users = []
    failed_users = []
    
    for row in csv_data:
        if len(row) < 9:
            failed_users.append(row)
            continue
        try:
            user_data = {
                'password': make_password(generate_random_password()),
                'username': row[0].upper(),
                'first_name': row[1].lower().capitalize() if len(row[1]) > 0 else 'NA',
                'last_name': row[2].lower().capitalize() if len(row[2]) > 0 else 'NA',
                'email': f"{row[0].lower()}@iiitdmj.ac.in",
                'is_staff': False,
                'is_superuser': False,
                'is_active': True,
                'date_joined': datetime.datetime.now().strftime("%Y-%m-%d"),
            }
            serializer = AuthUserSerializer(data=user_data)
            user = None
            if serializer.is_valid():
                user = serializer.save()
            extra_info_serializer = add_user_extra_info(row, user)
            extra_serializer = None
            if extra_info_serializer:
                extra_serializer = extra_info_serializer.save()
            role_serializer = add_user_designation_info(user.id)
            if role_serializer:
                with acting_as(request.user.username):
                    role_serializer.save()
            student_serializer = add_student_info(row, extra_serializer)
            if student_serializer:
                student_serializer.save()
            if user and extra_info_serializer and role_serializer and student_serializer:
                created_users.append(serializer.data)
        except Exception as e:
            logger.exception("Failed to import user from row: %s", row)
            failed_users.append(row)

    if(len(created_users) > 0):
        mail_to_user(created_users)
        
    response_data = {
        "message": f"{len(created_users)} users created successfully.",
        "created_users": created_users,
        "skipped_users_count": len(failed_users),
    }

    if failed_users:
        output = StringIO()
        writer = csv.writer(output)
        writer.writerow(headers)

        for failed_user in failed_users:
            writer.writerow(failed_user)

        output.seek(0)
        response_data["skipped_users_csv"] = output.getvalue()

    return Response(response_data, status=status.HTTP_201_CREATED)

@api_view(['GET'])
@permission_classes([IsAdminUser])
def bulk_export_users(request):
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="users_export.csv"'

    writer = csv.writer(response)
    writer.writerow(['username', 'first_name', 'last_name', 'email', 'is_staff', 'is_superuser'])
    users = AuthUser.objects.all()
    
    for user in users:
        writer.writerow([user.username, user.first_name, user.last_name, user.email, user.is_staff, user.is_superuser])
    
    return response

@api_view(['POST'])
@permission_classes([IsAdminUser])
def mail_to_whole_batch(request):
    emails = EMAIL_TEST_ARRAY
    email_list = emails.split(',')
    if(len(email_list) != 1):
        students = Student.objects.filter(batch=request.data.get('batch'), id__user__email__in=email_list)
    else:
        students = Student.objects.filter(batch=request.data.get('batch'))
        
    students_data = [student.id.user for student in students]
    try:
        configure_password_mail(students_data)
    except Exception as e:
        return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    return Response({"message": "Mail sent to whole batch successfully."}, status=status.HTTP_200_OK)

def download_sample_csv(request):
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="sample.csv"'

    writer = csv.writer(response)
    writer.writerow([
        "username", "first_name", "last_name", "sex", "category",
        "father_name", "mother_name", "batch", "programme", "title",
        "dob", "address", "phone_no", "department"
    ])
    return response
