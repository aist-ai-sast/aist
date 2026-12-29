import { useEffect, useState } from "react";

import RetestDialog from "../../components/retest/RetestDialog";

const BOX = "input.aist-retest-select";
const PAGE = "#aist-retest-page";
const START = "#aist-retest-start";
const ALL = "#aist-retest-all";

const boxesOnPage = () => [...document.querySelectorAll<HTMLInputElement>(BOX)];

/** The findings the panel now shown offers; none until its pipeline ends. */
const openFindings = (): number[] => JSON.parse(document.getElementById("aist-retest-open")?.textContent ?? "[]");

type Props = { previewUrl: string; startUrl: string; pipelinesUrl: string };

/** Drives the checkboxes of the findings table, which the server renders and replaces page by page. */
export default function RetestSelection({ previewUrl, startUrl, pipelinesUrl }: Props) {
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [asking, setAsking] = useState<number[] | null>(null);

  useEffect(() => {
    const paint = () => {
      const open = openFindings();
      const boxes = boxesOnPage();
      boxes.forEach((box) => { box.checked = selected.has(Number(box.value)); });
      const page = document.querySelector<HTMLInputElement>(PAGE);
      if (page) page.checked = boxes.length > 0 && boxes.every((box) => box.checked);
      const start = document.querySelector<HTMLButtonElement>(START);
      if (start) {
        start.disabled = selected.size === 0;
        start.querySelector("span")!.textContent = selected.size ? `Re-test ${selected.size} selected` : "Re-test selected";
      }
      const all = document.querySelector<HTMLButtonElement>(ALL);
      if (all) all.textContent = selected.size === open.length ? "Clear selection" : `Select all ${open.length} open`;
    };
    const change = ({ target }: Event) => {
      const box = target as HTMLInputElement;
      const changed = box.matches(PAGE) ? boxesOnPage() : box.matches(BOX) ? [box] : [];
      if (!changed.length) return;
      setSelected((now) => {
        const next = new Set(now);
        changed.forEach(({ value }) => (box.checked ? next.add(Number(value)) : next.delete(Number(value))));
        return next;
      });
    };
    const click = ({ target }: MouseEvent) => {
      const element = target as HTMLElement;
      if (element.closest(START)) setAsking([...selected]);
      if (element.closest(ALL)) setSelected(new Set(selected.size === openFindings().length ? [] : openFindings()));
    };
    paint();
    document.addEventListener("change", change);
    document.addEventListener("click", click);
    document.addEventListener("htmx:afterSettle", paint);
    return () => {
      document.removeEventListener("change", change);
      document.removeEventListener("click", click);
      document.removeEventListener("htmx:afterSettle", paint);
    };
  }, [selected]);

  if (!asking) return null;
  return (
    <RetestDialog appearance="admin" findings={asking} previewUrl={previewUrl} startUrl={startUrl}
      onClose={() => setAsking(null)} onStarted={() => window.location.assign(pipelinesUrl)} />
  );
}
