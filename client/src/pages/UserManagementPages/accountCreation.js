import dayjs from 'dayjs';

// The date picker gives a Date at local midnight. toISOString() converts it to
// UTC, which in IST is the previous day, so format the local date instead.
export const toApiDate = (date) => (date ? dayjs(date).format('YYYY-MM-DD') : null);

// Notification for a created faculty/staff account. The backend emails the
// login credentials; when that email fails the account still exists and the
// operator has to send credentials with Reset Password, so say so plainly.
export const createdAccountNotification = (result, label, icons) => {
    if (result?.email_sent) {
        return {
            icon: icons.check,
            title: `${label} created`,
            message: result.message,
            color: 'green',
            autoClose: 8000,
        };
    }
    return {
        icon: icons.warning,
        title: `${label} created, credentials not emailed`,
        message: result?.message || 'Use Reset Password to email login credentials.',
        color: 'orange',
        autoClose: false,
    };
};

// The backend returns a readable message for a rejected form.
export const creationErrorMessage = (error, label) => {
    const data = error?.response?.data;
    if (data?.missing_fields) {
        return `Missing required fields: ${data.missing_fields.join(', ')}`;
    }
    if (data?.message) {
        const details = data.data ? Object.values(data.data).flat().join(' ') : '';
        return details ? `${data.message}: ${details}` : data.message;
    }
    return `An error occurred while creating ${label.toLowerCase()}.`;
};

// Designations offered on Add Staff. Only Registrar is stored as a basic
// 'staff' designation; the department office roles (CSE Staff, ECE Staff, ...)
// and the academic section roles (acadadmin, Acad UG, ...) were created
// without a category. So offer everything that is not a faculty or student
// designation, grouped by what the name says, staff posts first.
const STAFF_GROUPS = [
    { label: 'Staff posts', test: (d) => d.category === 'staff' },
    { label: 'Department office', test: (d) => / staff$/i.test(d.name) || /^deptadmin_/i.test(d.name) },
    { label: 'Academic section', test: (d) => /acad/i.test(d.name) },
    { label: 'Other roles', test: () => true },
];

export const staffDesignationOptions = (designations) => {
    const groups = STAFF_GROUPS.map((g) => ({ group: g.label, items: [] }));
    designations
        .filter((d) => d.category !== 'faculty' && d.category !== 'student')
        .sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }))
        .forEach((d) => {
            const index = STAFF_GROUPS.findIndex((g) => g.test(d));
            groups[index].items.push({ value: `${d.id}`, label: d.name });
        });
    return groups.filter((g) => g.items.length > 0);
};

// One mailbox per account, and only institute mailboxes: the server checks
// both (and that no other account has the address); this gives the operator
// the format error while typing.
export const INSTITUTE_EMAIL_DOMAIN = 'iiitdmj.ac.in';

export const instituteEmailError = (email) => {
    const value = (email || '').trim();
    if (!value) return null;
    if (!/^[^\s@]+@[^\s@]+$/.test(value)) return 'Enter a valid email address.';
    if (value.split('@')[1].toLowerCase() !== INSTITUTE_EMAIL_DOMAIN) {
        return `Use an @${INSTITUTE_EMAIL_DOMAIN} address.`;
    }
    return null;
};
