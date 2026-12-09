import React from "react";
import { Table } from "antd";

/** The Ant Design sort order `ordering` names for column `key`. */
export function sortOrderOf(ordering, key) {
  if (ordering === key) return "ascend";
  if (ordering === `-${key}`) return "descend";
  return null;
}

/** The `ordering` value an Ant Design sorter change asks for: `key`, `-key`, or empty for the default. */
export function orderingOf(sorter) {
  const key = sorter?.column?.sortKey;
  if (!key || !sorter.order) return "";
  return sorter.order === "descend" ? `-${key}` : key;
}

/**
 * An Ant Design table whose rows the server orders.
 *
 * A column that names a `sortKey` gets a sortable header. The table never sorts rows itself: it
 * shows the order `ordering` names — `key` ascending, `-key` descending, empty for the server's
 * default — and reports a header click as the next such value through `onOrderingChange`.
 */
export function SortableTable({ columns, ordering, onOrderingChange, onChange, ...props }) {
  const sortable = columns.map((column) =>
    column.sortKey
      ? {
          ...column,
          sorter: true,
          sortOrder: sortOrderOf(ordering, column.sortKey),
          showSorterTooltip: false,
        }
      : column,
  );
  return (
    <Table
      {...props}
      columns={sortable}
      onChange={(pagination, filters, sorter, extra) => {
        if (extra.action === "sort") {
          onOrderingChange(orderingOf(Array.isArray(sorter) ? sorter[0] : sorter));
        }
        onChange?.(pagination, filters, sorter, extra);
      }}
    />
  );
}
