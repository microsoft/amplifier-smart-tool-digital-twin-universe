import { ArrowDown, ArrowUp, ChevronDown, ChevronRight } from "lucide-react";
import { useState } from "react";

import { StatusDot } from "@/components/StatusDot";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { groupByName, sortById, type Sort, type SortKey } from "@/lib/sort";
import { capitalize, toneForState } from "@/lib/status";
import { relativeTime } from "@/lib/time";
import type { UnreadableUniverse, Universe } from "@/lib/types";
import { cn } from "@/lib/utils";

// Phones keep the id and status; the profile is in the id and the group row, and both are in the panel.
const WIDE_ONLY = "hidden sm:table-cell";

const COLUMNS: [SortKey, string, string][] = [
  ["id", "ID", ""],
  ["name", "Profile", WIDE_ONLY],
  ["state", "Status", ""],
  ["created_at", "Created", WIDE_ONLY],
];

// A width of 100% with no room to spare gives the id whatever the other columns leave, cut short with an ellipsis.
const ID_CELL = "w-full max-w-0 font-medium";

// Ids of one profile share their start, so the cut goes in the middle and the end of the id always shows. The head
// is inline-block rather than a flex item, which would put a line break in the copied id. The head's room is the cell
// less 6ch, the width of six zeros, as wide as any six hex digits. Screen readers hear the two spans as two words, so a
// button showing an id also needs it as its label.
function Id({ id }: { id: string }) {
  return (
    <>
      <span className="inline-block max-w-[calc(100%-6ch)] truncate align-bottom">
        {id.slice(0, -6)}
      </span>
      <span>{id.slice(-6)}</span>
    </>
  );
}

const FOCUS_RING =
  "rounded-md outline-none focus-visible:ring-3 focus-visible:ring-ring/50";

function SortableHead({
  column,
  label,
  className,
  sort,
  onSort,
}: {
  column: SortKey;
  label: string;
  className: string;
  sort: Sort;
  onSort: (key: SortKey) => void;
}) {
  const active = sort.key === column;
  return (
    <TableHead
      className={cn("px-1", className)}
      aria-sort={
        active
          ? sort.direction === "asc"
            ? "ascending"
            : "descending"
          : undefined
      }
    >
      <button
        type="button"
        onClick={() => onSort(column)}
        className={cn(
          "inline-flex h-8 items-center gap-1 px-1 font-medium hover:text-foreground",
          FOCUS_RING,
          active ? "text-foreground" : "text-muted-foreground",
        )}
      >
        {label}
        {active &&
          (sort.direction === "asc" ? (
            <ArrowUp className="size-3.5" />
          ) : (
            <ArrowDown className="size-3.5" />
          ))}
      </button>
    </TableHead>
  );
}

function UniverseRow({
  universe,
  selected,
  onSelect,
  now,
  indented,
}: {
  universe: Universe;
  selected: boolean;
  onSelect: (id: string) => void;
  now: number;
  indented: boolean;
}) {
  return (
    <TableRow
      onClick={() => onSelect(universe.id)}
      className={cn(
        "cursor-pointer [&>td]:py-3",
        selected && "bg-primary/8 hover:bg-primary/10",
      )}
    >
      <TableCell className={indented ? "pl-8" : "pl-2"}>
        <span
          className={cn(
            "flex size-4 items-center justify-center rounded-full border",
            selected ? "border-primary" : "border-input",
          )}
        >
          {selected && <span className="size-2 rounded-full bg-primary" />}
        </span>
      </TableCell>
      <TableCell className={ID_CELL} title={universe.id}>
        {/* Its click reaches the row's handler, so the whole row and the keyboard select the same way. */}
        <button
          type="button"
          aria-pressed={selected}
          aria-label={universe.id}
          data-universe={universe.id}
          className={cn("block w-full text-left", FOCUS_RING)}
        >
          <Id id={universe.id} />
        </button>
      </TableCell>
      <TableCell className={WIDE_ONLY}>{universe.name}</TableCell>
      <TableCell>
        <StatusDot
          tone={toneForState(universe.state)}
          label={capitalize(universe.state)}
        />
      </TableCell>
      <TableCell
        className={cn("text-muted-foreground", WIDE_ONLY)}
        title={new Date(universe.created_at).toLocaleString()}
      >
        {relativeTime(universe.created_at, now)}
      </TableCell>
    </TableRow>
  );
}

function UnreadableRow({ universe }: { universe: UnreadableUniverse }) {
  const [open, setOpen] = useState(false);
  const detailsId = `unreadable-${universe.id}`;
  return (
    <>
      <TableRow
        className={cn(
          "hover:bg-transparent has-aria-expanded:bg-transparent [&>td]:py-3",
          open && "border-b-0",
        )}
      >
        <TableCell />
        <TableCell className={ID_CELL} title={universe.id}>
          <span className="block">
            <Id id={universe.id} />
          </span>
        </TableCell>
        {/* Wrapping on phones keeps the Status column narrow, which leaves the ids room. */}
        <TableCell colSpan={3} className="whitespace-normal">
          <span className="flex flex-wrap items-center gap-x-2">
            <StatusDot tone="red" label="Unreadable" />
            <Button
              variant="ghost"
              size="xs"
              aria-expanded={open}
              aria-controls={detailsId}
              onClick={() => setOpen(!open)}
            >
              Details
              {open ? (
                <ChevronDown data-icon="inline-end" />
              ) : (
                <ChevronRight data-icon="inline-end" />
              )}
            </Button>
          </span>
        </TableCell>
      </TableRow>
      {open && (
        <TableRow id={detailsId} className="hover:bg-transparent">
          <TableCell />
          <TableCell
            colSpan={4}
            className="pt-0 pb-3 wrap-anywhere whitespace-normal text-muted-foreground"
          >
            {universe.reason} {universe.remedy}
          </TableCell>
        </TableRow>
      )}
    </>
  );
}

export function UniverseTable({
  universes,
  unreadable,
  grouped,
  sort,
  onSort,
  selectedId,
  onSelect,
  now,
  emptyMessage,
}: {
  universes: Universe[];
  unreadable: UnreadableUniverse[];
  grouped: boolean;
  sort: Sort;
  onSort: (key: SortKey) => void;
  selectedId: string | null;
  onSelect: (id: string) => void;
  now: number;
  emptyMessage: string;
}) {
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());

  function toggleGroup(name: string) {
    const next = new Set(collapsed);
    if (!next.delete(name)) {
      next.add(name);
    }
    setCollapsed(next);
  }

  // Unreadable universes have no profile, state, or creation time, so only an ungrouped id sort can place them.
  const byId = !grouped && sort.key === "id";

  const row = (universe: Universe, indented: boolean) => (
    <UniverseRow
      key={universe.id}
      universe={universe}
      selected={universe.id === selectedId}
      onSelect={onSelect}
      now={now}
      indented={indented}
    />
  );

  return (
    <Table>
      <TableHeader>
        <TableRow className="hover:bg-transparent">
          <TableHead className="w-12" />
          {COLUMNS.map(([column, label, className]) => (
            <SortableHead
              key={column}
              column={column}
              label={label}
              className={className}
              sort={sort}
              onSort={onSort}
            />
          ))}
        </TableRow>
      </TableHeader>
      <TableBody>
        {universes.length === 0 && unreadable.length === 0 && (
          <TableRow className="hover:bg-transparent">
            <TableCell
              colSpan={5}
              className="py-10 text-center whitespace-normal text-muted-foreground"
            >
              {emptyMessage}
            </TableCell>
          </TableRow>
        )}
        {byId &&
          sortById([...universes, ...unreadable], sort.direction).map(
            (universe) =>
              "code" in universe ? (
                <UnreadableRow key={universe.id} universe={universe} />
              ) : (
                row(universe, false)
              ),
          )}
        {!grouped && !byId && universes.map((universe) => row(universe, false))}
        {grouped &&
          groupByName(universes).map(([name, members]) => {
            const open = !collapsed.has(name);
            return [
              <TableRow
                key={`group:${name}`}
                onClick={() => toggleGroup(name)}
                className="cursor-pointer bg-muted/30 hover:bg-muted/50 has-aria-expanded:bg-muted/30 has-aria-expanded:hover:bg-muted/50"
              >
                <TableCell colSpan={5} className="py-2">
                  <button
                    type="button"
                    aria-expanded={open}
                    className={cn(
                      "inline-flex items-center gap-2 font-medium",
                      FOCUS_RING,
                    )}
                  >
                    {open ? (
                      <ChevronDown className="size-4 text-muted-foreground" />
                    ) : (
                      <ChevronRight className="size-4 text-muted-foreground" />
                    )}
                    {name}{" "}
                    <span className="font-normal text-muted-foreground">
                      {members.length}
                    </span>
                  </button>
                </TableCell>
              </TableRow>,
              ...(open ? members.map((universe) => row(universe, true)) : []),
            ];
          })}
        {!byId &&
          unreadable.map((universe) => (
            <UnreadableRow key={universe.id} universe={universe} />
          ))}
      </TableBody>
    </Table>
  );
}
