/* eslint-disable react/prop-types -- every prop is passed through to Mantine's Select/MultiSelect */
import { forwardRef, useEffect, useRef, useState } from 'react';
import { MultiSelect as MantineMultiSelect, Select as MantineSelect } from '@mantine/core';
import { useMergedRef } from '@mantine/hooks';

// Time allowed to cross the gap between the field and its option list.
const CLOSE_DELAY_MS = 200;

// Mantine's Select/MultiSelect open on click and stay open until something
// else is clicked. These open when the mouse is over the field and close
// shortly after it leaves both the field and the option list.
//
// - Clicking the field keeps it open (Mantine's own click would toggle the
//   list shut again right after hover opened it).
// - After the list is closed by picking an option, Escape or a click outside,
//   the pointer is usually still over the field; hover does not reopen it
//   until the pointer has really left the field and come back.
// - A searchable field you are typing in stays open until you click away,
//   so moving the mouse while typing does not lose the list.
// - The list is rendered in a portal; React still treats it as inside the
//   wrapper, so moving onto it counts as staying.
// - The wrapper is display: contents, so it does not change any layout.
const withHoverDropdown = (Component, displayName) => {
    const HoverDropdown = forwardRef(function HoverDropdown(props, ref) {
        const { disabled, readOnly, searchable, onClick, onDropdownOpen, onDropdownClose } = props;
        const [opened, setOpened] = useState(false);
        const inputRef = useRef(null);
        const mergedRef = useMergedRef(ref, inputRef);
        const closeTimer = useRef(null);
        const pointerInside = useRef(false);
        // Set when Mantine closes the list under the pointer; cleared once the
        // pointer has left.
        const hoverSuppressed = useRef(false);

        const cancelClose = () => clearTimeout(closeTimer.current);
        useEffect(() => cancelClose, []);

        const show = () => {
            cancelClose();
            if (!disabled && !readOnly) setOpened(true);
        };

        const hoverOpen = () => {
            pointerInside.current = true;
            cancelClose();
            if (!hoverSuppressed.current) show();
        };

        const scheduleClose = () => {
            pointerInside.current = false;
            cancelClose();
            closeTimer.current = setTimeout(() => {
                hoverSuppressed.current = false;
                const typing = searchable && document.activeElement === inputRef.current;
                if (!typing) setOpened(false);
            }, CLOSE_DELAY_MS);
        };

        return (
            <div style={{ display: 'contents' }} onMouseEnter={hoverOpen} onMouseLeave={scheduleClose}>
                <Component
                    {...props}
                    ref={mergedRef}
                    dropdownOpened={opened}
                    onDropdownOpen={() => {
                        hoverSuppressed.current = false;
                        setOpened(true);
                        onDropdownOpen?.();
                    }}
                    onDropdownClose={() => {
                        hoverSuppressed.current = pointerInside.current;
                        setOpened(false);
                        onDropdownClose?.();
                    }}
                    onClick={(event) => {
                        hoverSuppressed.current = false;
                        show();
                        onClick?.(event);
                    }}
                />
            </div>
        );
    });
    HoverDropdown.displayName = displayName;
    return HoverDropdown;
};

export const Select = withHoverDropdown(MantineSelect, 'HoverSelect');
export const MultiSelect = withHoverDropdown(MantineMultiSelect, 'HoverMultiSelect');
