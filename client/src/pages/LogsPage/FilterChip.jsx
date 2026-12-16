/* eslint-disable react/prop-types */
import { Badge, Tooltip, UnstyledButton } from "@mantine/core";

// Any value on the page: click it to filter everything by it.
const FilterChip = ({ field, value, label, color = "gray", onFilter }) => {
  if (value === null || value === undefined || value === "") return null;
  return (
    <Tooltip label={`Filter by ${field.replace("_", " ")}`} openDelay={400} withArrow>
      <UnstyledButton
        onClick={(event) => {
          event.stopPropagation();
          onFilter(field, String(value));
        }}
        aria-label={`Filter by ${field} ${value}`}
        style={{ flexShrink: 0 }}
      >
        <Badge variant="light" color={color} radius="sm" tt="none" style={{ cursor: "pointer" }}>
          {label ?? value}
        </Badge>
      </UnstyledButton>
    </Tooltip>
  );
};

export default FilterChip;
