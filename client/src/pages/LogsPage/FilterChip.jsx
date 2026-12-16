/* eslint-disable react/prop-types */
import { Badge, Tooltip, UnstyledButton } from "@mantine/core";
import { MULTI_FILTERS, splitValues, useActiveFilters } from "./useLogFilters";

// Any value on the page: click it to filter by it, click again to remove it.
// Several values of the same kind (two users, two IPs) show rows matching any of them.
const FilterChip = ({ field, value, label, color = "gray", onFilter }) => {
  const filters = useActiveFilters();
  if (value === null || value === undefined || value === "") return null;
  const active = MULTI_FILTERS.includes(field) ? splitValues(filters[field]).includes(String(value)) : filters[field] === String(value);
  const name = field.replace("_", " ");
  return (
    <Tooltip label={active ? `Remove this ${name} from the filter` : `Filter by this ${name}`} openDelay={400} withArrow>
      <UnstyledButton
        onClick={(event) => {
          event.stopPropagation();
          onFilter(field, String(value));
        }}
        aria-label={`${active ? "Remove filter" : "Filter by"} ${field} ${value}`}
        aria-pressed={active}
        style={{ flexShrink: 0 }}
      >
        {/* Explicit width: in a squeezed table cell an ellipsis label would shrink to nothing. */}
        <Badge variant={active ? "filled" : "light"} color={color} radius="sm" tt="none"
          style={{ cursor: "pointer", width: "max-content", maxWidth: 280 }}>
          {label ?? value}
        </Badge>
      </UnstyledButton>
    </Tooltip>
  );
};

export default FilterChip;
