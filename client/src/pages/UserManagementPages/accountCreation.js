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
