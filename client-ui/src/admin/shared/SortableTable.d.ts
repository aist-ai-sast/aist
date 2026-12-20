import type { ReactElement } from "react";
import type { TableColumnType, TableProps } from "antd";

export function SortableTable<T extends object>(props: Omit<TableProps<T>, "columns"> & {
  columns: (TableColumnType<T> & { sortKey?: string })[];
  ordering: string;
  onOrderingChange: (order: string) => void;
}): ReactElement;
