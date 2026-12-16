/* eslint-disable react/prop-types */
import { useEffect, useState } from "react";
import { Center, Drawer, Loader, Text, Timeline } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { fetchRecordHistory } from "../../api/Logs";
import ChangeList from "./ChangeList";
import { SOURCE_COLORS, errorMessage, ist } from "./format";

// Every recorded change to one row, oldest first, whoever made it.
const RecordHistoryDrawer = ({ record, onClose }) => {
  const [rows, setRows] = useState(null);

  useEffect(() => {
    if (!record) return undefined;
    let alive = true;
    setRows(null);
    fetchRecordHistory(record.tbl, record.pk)
      .then((data) => alive && setRows(data.results))
      .catch((error) => {
        if (alive) setRows([]);
        notifications.show({ color: "red", message: errorMessage(error, "Could not load the record history.") });
      });
    return () => {
      alive = false;
    };
  }, [record]);

  const title = rows?.length ? `${rows[0].label} ${rows[0].record || record?.pk}` : "Record history";
  return (
    <Drawer opened={!!record} onClose={onClose} position="right" size="lg" title={<Text fw={700}>{title}</Text>}>
      <Text size="xs" c="dimmed" mb="md">
        Table {record?.tbl}, id {record?.pk}. Every change kept on this server (one year), oldest first. Times are IST.
      </Text>
      {rows === null ? <Center py="xl"><Loader /></Center> : rows.length === 0 ? (
        <Text c="dimmed">No changes recorded for this record.</Text>
      ) : (
        <Timeline bulletSize={14} lineWidth={2}>
          {rows.map((row) => (
            <Timeline.Item key={row.id} color={SOURCE_COLORS[row.source]}
              title={<Text size="sm" fw={600}>{ist(row.ts)}</Text>}>
              <ChangeList rows={[row]} showSource />
            </Timeline.Item>
          ))}
        </Timeline>
      )}
    </Drawer>
  );
};

export default RecordHistoryDrawer;
