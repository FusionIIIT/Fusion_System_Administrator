/* eslint-disable react/prop-types */
import { useState } from "react";
import { Anchor, Button, Group, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { cancelFacultyStatus } from "../../api/FacultyStatus";
import { errorMessage, upcomingText } from "./status";

/** The next scheduled change, with a two-step Cancel. */
const UpcomingNote = ({ upcoming, onCancelled, prefix = true, kind = "faculty" }) => {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!upcoming) return null;

  const cancel = async () => {
    setBusy(true);
    try {
      const res = await cancelFacultyStatus(upcoming.id, kind);
      notifications.show({ title: "Cancelled", message: res.message, color: "green" });
      onCancelled();
    } catch (error) {
      notifications.show({ title: "Error", message: errorMessage(error, "Could not cancel."), color: "red" });
    } finally {
      setBusy(false);
      setAsking(false);
    }
  };

  return (
    <Group gap={6} wrap="nowrap" onClick={(e) => e.stopPropagation()}>
      <Text size="xs" c="orange.8" style={{ whiteSpace: "nowrap" }}>
        {prefix ? "Upcoming: " : ""}
        {upcomingText(upcoming)}
      </Text>
      {asking ? (
        <>
          <Button size="compact-xs" color="red" variant="light" loading={busy} onClick={cancel}>
            Cancel it
          </Button>
          <Button size="compact-xs" variant="subtle" color="gray" onClick={() => setAsking(false)}>
            Keep
          </Button>
        </>
      ) : (
        <Anchor size="xs" component="button" type="button" onClick={() => setAsking(true)}>
          Cancel
        </Anchor>
      )}
    </Group>
  );
};

export default UpcomingNote;
