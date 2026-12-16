/* eslint-disable react/prop-types */
import { useEffect, useState } from "react";
import { Alert, Badge, Button, Group, Stack, Text, TextInput } from "@mantine/core";
import { DateInput } from "@mantine/dates";
import dayjs from "dayjs";
import customParseFormat from "dayjs/plugin/customParseFormat";
import { Select } from "../HoverSelect/HoverSelect";
import { DATE_FORMAT, KEEPS_LOGIN, TEMPORARY, badgeColor } from "./status";

dayjs.extend(customParseFormat);

const OTHER = "OTHER";
const OTHER_MAX = 100;
const REMARKS_MAX = 255;

// A typed date is day-first. Without a strict parser dayjs falls back to
// new Date(), which reads 05-07-2026 as 7 May.
const parseTypedDate = (value) => {
  const parsed = dayjs(value.trim(), DATE_FORMAT, true);
  return parsed.isValid() ? parsed.toDate() : null;
};
const toApiDate = (date) => (date ? dayjs(date).format("YYYY-MM-DD") : null);

export const StatusBadge = ({ status, label }) => (
  <Badge color={badgeColor(status)} variant="light" radius="sm" tt="none" style={{ minWidth: "max-content" }}>
    {label}
  </Badge>
);

/** Shown when the status and the account disagree. */
export const MismatchBadge = ({ row }) => {
  if (row.pending)
    return (
      <Badge color="yellow" variant="light" radius="sm" tt="none" style={{ minWidth: "max-content" }}
        title="The status's date has come; login changes at the next run (00:05 IST or when the scheduler restarts).">
        Not applied yet
      </Badge>
    );
  if (row.in_line === false)
    return (
      <Badge color="orange" variant="light" radius="sm" tt="none" style={{ minWidth: "max-content" }}
        title="Recorded before status decided login. Save the same status again to apply it, or set the right one.">
        Login does not match
      </Badge>
    );
  return null;
};

export const LoginBadge = ({ canLogin }) => (
  <Badge color={canLogin ? "green" : "red"} variant="dot" radius="sm" tt="none" style={{ minWidth: "max-content" }}>
    {canLogin ? "Can log in" : "Cut"}
  </Badge>
);

const effectLine = (status, date, count, cutCount) => {
  if (!status) return null;
  const later = date && dayjs(date).startOf("day").isAfter(dayjs().startOf("day"));
  const when = later ? ` on ${dayjs(date).format(DATE_FORMAT)}.` : " now.";
  const people = (n) => (n === 1 ? "1 faculty member" : `${n} faculty`);
  if (KEEPS_LOGIN.includes(status)) {
    return cutCount
      ? { cuts: false, text: `Login will be turned back on for ${people(cutCount)}${when}` }
      : { cuts: false, text: "Login stays on." };
  }
  return { cuts: true, text: `Login will be cut for ${people(count)}${when}` };
};

const BACKDATED_NOTE = "Backdated: if a status with a later date is already recorded, that one still decides.";

/**
 * Status, With effect from and Remarks, with what the change does to login.
 * A change that cuts login needs a second click. onSubmit gets
 * { status, other_text, effective_from (YYYY-MM-DD), remarks, returns_on } and
 * returns a promise; the form resets when it resolves. For a status listed in
 * `temporary` (deputation, leave, suspension) an optional Returns on date
 * schedules In Service for that day.
 */
const StatusChangeForm = ({
  options,
  temporary = TEMPORARY,
  count = 1,
  cutCount = 0,
  initialStatus = null,
  onSubmit,
  onCancel,
  submitting,
}) => {
  const blank = { status: initialStatus, other_text: "", effective_from: new Date(), remarks: "", returns_on: null };
  const [form, setForm] = useState(blank);
  const [confirming, setConfirming] = useState(false);

  useEffect(() => {
    setForm({ ...blank, status: initialStatus });
    setConfirming(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialStatus]);

  const set = (key, value) => {
    setConfirming(false);
    setForm((prev) => ({ ...prev, [key]: value }));
  };
  const isOther = form.status === OTHER;
  const isTemporary = temporary.includes(form.status);
  const returnsOn = isTemporary ? form.returns_on : null;
  const returnTooEarly =
    returnsOn && form.effective_from && !dayjs(returnsOn).startOf("day").isAfter(dayjs(form.effective_from).startOf("day"));
  const canSave =
    form.status && form.effective_from && (!isOther || form.other_text.trim()) && count > 0 && !returnTooEarly;
  const effect = effectLine(form.status, form.effective_from, count, cutCount);
  const backdated = form.effective_from && dayjs(form.effective_from).startOf("day").isBefore(dayjs().startOf("day"));

  const submit = async () => {
    if (effect?.cuts && !confirming) {
      setConfirming(true);
      return;
    }
    const ok = await onSubmit({
      status: form.status,
      other_text: isOther ? form.other_text.trim() : "",
      effective_from: toApiDate(form.effective_from),
      remarks: form.remarks.trim(),
      returns_on: returnsOn ? toApiDate(returnsOn) : null,
    });
    setConfirming(false);
    if (ok !== false) setForm({ ...blank, status: form.status });
  };

  return (
    <Stack gap="sm">
      <Select
        label="Status"
        data={options}
        value={form.status}
        onChange={(v) => set("status", v)}
        allowDeselect={false}
        required
      />
      {isOther && (
        <TextInput
          label="Specify"
          placeholder="Describe the status"
          value={form.other_text}
          onChange={(e) => set("other_text", e.currentTarget.value)}
          maxLength={OTHER_MAX}
          required
        />
      )}
      <DateInput
        label="With effect from"
        placeholder="Pick a date"
        valueFormat={DATE_FORMAT}
        dateParser={parseTypedDate}
        value={form.effective_from}
        onChange={(v) => set("effective_from", v)}
        required
      />
      {isTemporary && (
        <DateInput
          label="Returns on"
          description="Optional. Login comes back by itself on this day (In Service)."
          placeholder="Leave empty to restore by hand"
          valueFormat={DATE_FORMAT}
          dateParser={parseTypedDate}
          value={form.returns_on}
          onChange={(v) => set("returns_on", v)}
          minDate={form.effective_from ? dayjs(form.effective_from).add(1, "day").toDate() : undefined}
          error={returnTooEarly ? "Must be after With effect from" : null}
          clearable
        />
      )}
      <TextInput
        label="Remarks / order no."
        placeholder="Optional"
        value={form.remarks}
        onChange={(e) => set("remarks", e.currentTarget.value)}
        maxLength={REMARKS_MAX}
      />
      {effect && (
        <Alert color={effect.cuts ? "red" : "green"} variant="light" py="xs">
          <Text size="sm">{effect.text}</Text>
          {effect.cuts && returnsOn && !returnTooEarly && (
            <Text size="sm">Back In Service on {dayjs(returnsOn).format(DATE_FORMAT)}: login comes back.</Text>
          )}
          {backdated && (
            <Text size="xs" c="dimmed" mt={4}>
              {BACKDATED_NOTE}
            </Text>
          )}
        </Alert>
      )}
      <Group justify="flex-end">
        <Button variant="default" onClick={onCancel}>
          Close
        </Button>
        <Button onClick={submit} loading={submitting} disabled={!canSave} color={confirming ? "red" : undefined}>
          {confirming ? "Confirm: cut login" : "Save"}
        </Button>
      </Group>
    </Stack>
  );
};

export default StatusChangeForm;
