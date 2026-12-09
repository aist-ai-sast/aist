import { useState } from "react";
import { selects } from "./QueueSpend.jsx";

const matches = (row, selection) =>
  Object.entries(selection || {}).every(([facet, value]) =>
    row.presentation?.facets?.[facet]?.includes(value),
  );

/**
 * Which rows of a queue snapshot the workbench lists: those the chosen phase, status, work type,
 * result, collection, scope or measure and the search text keep. It never reorders them.
 */
export function useQueueSelection(run) {
  const presentation = run.page.presentation;
  const items = run.page.items;
  const [chosen, setChosen] = useState(),
    [collection, setCollection] = useState(),
    [scope, setScope] = useState(),
    [group, setGroup] = useState(),
    [result, setResult] = useState(),
    [status, setStatus] = useState(),
    [query, setQuery] = useState(""),
    [page, setPage] = useState(1);

  const phases = presentation?.phases || run.descriptor.vocabulary.phase || [];
  const phase = phases.find(
    (p) =>
      p.id === (chosen === undefined ? presentation?.default_phase_id : chosen),
  );
  const collections = presentation?.collections || [];
  const selectedCollection = collections.find(
    (c) =>
      c.id ===
      (collection === undefined
        ? presentation?.default_collection_id
        : collection),
  );
  const scopes = phase?.collections || [];
  const selectedScope = scopes.find(
    (c) =>
      c.id === (scope === undefined ? phase?.default_collection_id : scope),
  );
  const groups =
    phase?.groups ||
    presentation?.groups ||
    run.descriptor.vocabulary.contract ||
    [];
  const statuses =
    phase?.counts ||
    presentation?.counts ||
    run.descriptor.vocabulary.status ||
    [];
  const selectedGroup = groups.find((g) => g.id === group);
  // Every measure a click above the table can choose, statuses included.
  const selectable = [
    phase?.remaining,
    phase?.not_run,
    ...statuses,
    ...[
      ...(phase?.spend?.measures || []),
      ...(presentation?.spend?.measures || []),
    ].filter(selects),
  ].filter(Boolean);
  const selectedStatus =
    status === undefined
      ? undefined
      : selectable.find((item) => item.id === status);
  const selectedResult = phase?.results?.find((r) => r.id === result);
  const filters = [
    selectedCollection,
    selectedScope,
    selectedGroup,
    selectedStatus,
    selectedResult,
  ].filter(Boolean);
  const missingFilter =
    (status !== undefined && !selectedStatus) ||
    (group !== undefined && !selectedGroup) ||
    (result !== undefined && !selectedResult);
  const rows = items.filter(
    (row) =>
      !missingFilter &&
      (!phase || row.phase === phase.id) &&
      (!selectedStatus ||
        selects(selectedStatus) ||
        row.status === selectedStatus.id) &&
      (!selectedGroup ||
        selects(selectedGroup) ||
        row.agent_contract === selectedGroup.id) &&
      filters.every((filter) => matches(row, filter.selection)) &&
      JSON.stringify(row)
        .toLocaleLowerCase()
        .includes(query.toLocaleLowerCase()),
  );

  const reset = () => {
    setScope(undefined);
    setGroup(undefined);
    setResult(undefined);
    setStatus(undefined);
    setQuery("");
    setPage(1);
  };
  const choosePhase = (id) => {
    setChosen(id);
    setCollection(undefined);
    reset();
  };
  // A measure chosen above the table lists its rows across every collection and scope.
  const chooseMeasure = (id) => {
    reset();
    setScope(null);
    setCollection(null);
    setStatus(id);
  };

  return {
    phases,
    phase,
    collections,
    selectedCollection,
    scopes,
    selectedScope,
    groups,
    statuses,
    selectedStatus,
    status,
    group,
    result,
    query,
    page,
    rows,
    filtered: Boolean(status || query || group || result),
    setPage,
    reset,
    choosePhase,
    chooseMeasure,
    chooseRunMeasure: (id) => {
      choosePhase(null);
      chooseMeasure(id);
    },
    chooseCollection: (id) => {
      setCollection(id);
      setChosen(null);
      reset();
      setScope(null);
    },
    chooseScope: (id) => {
      reset();
      setScope(id);
    },
    toggleResult: (id) => {
      reset();
      setScope(null);
      setCollection(null);
      setResult(result === id ? undefined : id);
    },
    search: (text) => {
      setQuery(text);
      setPage(1);
    },
    filterStatus: (id) => {
      setStatus(id);
      setPage(1);
    },
    filterGroup: (id) => {
      setGroup(id);
      setPage(1);
    },
  };
}
