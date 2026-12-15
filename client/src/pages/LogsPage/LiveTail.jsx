/* eslint-disable react/prop-types */
import { useEffect, useRef, useState } from "react";
import { Badge, Button, Group, Paper, ScrollArea, Text } from "@mantine/core";
import { FaPause, FaPlay } from "react-icons/fa";
import { fetchTail } from "../../api/Logs";
import { APP_LABELS, ist, levelColor } from "./format";

const POLL_MS = 3000;
const MAX_LINES = 1000;

const LiveTail = ({ f }) => {
  const { apiParams } = f;
  const [lines, setLines] = useState([]);
  const [paused, setPaused] = useState(false);
  const [unseen, setUnseen] = useState(0);
  const [failed, setFailed] = useState(false);
  const cursor = useRef(null);
  const viewport = useRef(null);
  const atBottom = useRef(true);

  // Same filters as the rest of the page, but always "from now on".
  const filters = { ...apiParams };
  delete filters.from;
  delete filters.to;
  const key = JSON.stringify(filters);

  useEffect(() => {
    cursor.current = null;
    setLines([]);
    setUnseen(0);
  }, [key]);

  useEffect(() => {
    if (paused) return undefined;
    let alive = true;
    const poll = async () => {
      if (document.visibilityState !== "visible") return;
      try {
        const params = { ...JSON.parse(key) };
        if (cursor.current) params.after = cursor.current;
        const data = await fetchTail(params);
        if (!alive) return;
        setFailed(false);
        cursor.current = data.cursor;
        if (data.items.length) {
          setLines((old) => [...old, ...data.items].slice(-MAX_LINES));
          if (!atBottom.current) setUnseen((n) => n + data.items.length);
        }
      } catch {
        if (alive) setFailed(true);
      }
    };
    poll();
    const timer = setInterval(poll, POLL_MS);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [paused, key]);

  useEffect(() => {
    if (atBottom.current && viewport.current) viewport.current.scrollTo({ top: viewport.current.scrollHeight });
  }, [lines]);

  const toBottom = () => {
    viewport.current?.scrollTo({ top: viewport.current.scrollHeight, behavior: "smooth" });
    atBottom.current = true;
    setUnseen(0);
  };

  return (
    <Paper withBorder radius="md" p="sm">
      <Group justify="space-between" mb="xs">
        <Group gap="xs">
          <Badge color={paused ? "gray" : failed ? "orange" : "green"} variant="dot" tt="none">
            {paused ? "Paused" : failed ? "Reconnecting…" : "Live"}
          </Badge>
          <Text size="xs" c="dimmed">New warnings, errors and requests every {POLL_MS / 1000} s · the page filters apply</Text>
        </Group>
        <Group gap="xs">
          {unseen > 0 && <Button size="xs" variant="light" onClick={toBottom}>{unseen} new lines</Button>}
          <Button size="xs" variant="default" leftSection={paused ? <FaPlay /> : <FaPause />} onClick={() => setPaused((p) => !p)}>
            {paused ? "Resume" : "Pause"}
          </Button>
        </Group>
      </Group>
      <ScrollArea h={520} viewportRef={viewport} type="auto"
        onScrollPositionChange={({ y }) => {
          const el = viewport.current;
          atBottom.current = !el || el.scrollHeight - el.clientHeight - y < 24;
          if (atBottom.current) setUnseen(0);
        }}
        bg="var(--mantine-color-dark-8)" style={{ borderRadius: 6 }}>
        <div style={{ padding: 8, fontFamily: "var(--mantine-font-family-monospace)", fontSize: 12 }}>
          {lines.length === 0 && <Text size="xs" c="gray.5">Waiting for new lines…</Text>}
          {lines.map((line) => (
            <div key={`${line.type}-${line.id}`} style={{ whiteSpace: "pre-wrap", wordBreak: "break-all", lineHeight: 1.5 }}>
              <span style={{ color: "var(--mantine-color-gray-5)" }}>{ist(line.ts, "DD-MM HH:mm:ss")} </span>
              <span style={{ color: `var(--mantine-color-${levelColor(line.level)}-4)` }}>
                {(line.type === "request" ? String(line.status ?? "") : line.level).toUpperCase().padEnd(8)}
              </span>
              <span style={{ color: "var(--mantine-color-cyan-3)" }}>{(APP_LABELS[line.app] || line.app).padEnd(13)}</span>
              <span style={{ color: "var(--mantine-color-gray-2)" }}>{line.text}</span>
              {line.ip && <span style={{ color: "var(--mantine-color-gray-6)" }}> · {line.ip}</span>}
            </div>
          ))}
        </div>
      </ScrollArea>
    </Paper>
  );
};

export default LiveTail;
