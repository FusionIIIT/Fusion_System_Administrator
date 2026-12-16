/* eslint-disable react/prop-types */
import { Anchor, Badge, Group, Stack, Text, Tooltip } from "@mantine/core";
import { SOURCE_COLORS, SOURCE_LABELS, auditValue, ist } from "./format";

const OP_TEXT = { I: "added", D: "deleted", T: "emptied (whole table)" };

// One line per changed field: "Grade 23BCS265 · CS3011: Grade B → A".
const ChangeList = ({ rows, onRecord, showSource = false, showTime = false }) => {
  if (!rows?.length) return <Text size="sm" c="dimmed">No data changes recorded for this.</Text>;
  return (
    <Stack gap={6}>
      {rows.map((row) => (
        <Group key={row.id} gap="xs" align="flex-start" wrap="nowrap">
          {showTime && <Text size="xs" c="dimmed" w={140} style={{ flexShrink: 0 }}>{ist(row.ts)}</Text>}
          {showSource && (
            <Tooltip label={row.source_text} withArrow multiline w={300}>
              <Badge size="sm" variant="light" color={SOURCE_COLORS[row.source]} tt="none" style={{ flexShrink: 0 }}>
                {SOURCE_LABELS[row.source]}
              </Badge>
            </Tooltip>
          )}
          <Stack gap={0} style={{ minWidth: 0 }}>
            <Text size="sm">
              <Text span fw={600}>{row.label}</Text>{" "}
              {onRecord ? (
                <Anchor component="button" type="button" size="sm" onClick={() => onRecord(row.tbl, row.record_pk)}>
                  {row.record || row.record_pk}
                </Anchor>
              ) : (row.record || row.record_pk)}
              {OP_TEXT[row.op] && <Text span c={row.op === "D" ? "red" : "green"}> {OP_TEXT[row.op]}</Text>}
            </Text>
            {row.op === "U" && row.changes.map((c) => (
              <Text key={c.field} size="xs" style={{ wordBreak: "break-word" }}>
                {c.label}: <Text span c="red.7" td="line-through">{auditValue(c.old)}</Text> →{" "}
                <Text span c="green.8" fw={600}>{auditValue(c.new)}</Text>
              </Text>
            ))}
            {(row.op === "I" || row.op === "D") && row.changes.length > 0 && (
              <Text size="xs" c={row.op === "D" ? "red.7" : undefined} style={{ wordBreak: "break-word" }}>
                {row.changes.map((c) => `${c.label}: ${auditValue(row.op === "D" ? c.old : c.new)}`).join(" · ")}
              </Text>
            )}
            {showSource && <Text size="xs" c="dimmed">{row.source_text}</Text>}
          </Stack>
        </Group>
      ))}
    </Stack>
  );
};

export default ChangeList;
