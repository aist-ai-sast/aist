import React from "react";
import { Collapse, Descriptions, Space } from "antd";
import { RowLink } from "./RowLink.jsx";
import { TermTag } from "./terms.jsx";

/** One entry's facts, each under its own label. */
function Facts({ run, facts, onNavigate }) {
  return (
    <Descriptions
      size="small"
      column={1}
      items={facts.map((fact, index) => ({
        key: index,
        label: fact.label,
        children: (
          <Space direction="vertical" size={0}>
            {fact.text}
            {fact.links.map((link) => (
              <RowLink
                key={link.item_id}
                run={run}
                itemId={link.item_id}
                label={link.label}
                onNavigate={onNavigate}
              />
            ))}
          </Space>
        ),
      }))}
    />
  );
}

/** A group's entries: a titled one opens on demand, an untitled one shows its facts directly. */
function Entries({ run, entries, onNavigate }) {
  return entries.map((entry) => {
    const facts = (
      <Facts run={run} facts={entry.facts} onNavigate={onNavigate} />
    );
    return entry.title ? (
      <Collapse
        key={entry.id}
        ghost
        size="small"
        items={[{ key: entry.id, label: entry.title, children: facts }]}
      />
    ) : (
      <React.Fragment key={entry.id}>{facts}</React.Fragment>
    );
  });
}

/** Neighbouring groups that have a heading share one block; each group without one is a block of its own. */
const blocksOf = (groups) =>
  groups.reduce((blocks, group) => {
    const last = blocks.at(-1);
    if (group.heading && last?.[0].heading) last.push(group);
    else blocks.push([group]);
    return blocks;
  }, []);

/** The sections DAST describes for a row's card, laid out in the order and grouping it gives. */
export function CardSections({ run, row, onNavigate }) {
  const entriesOf = (group) => (
    <Entries run={run} entries={group.entries} onNavigate={onNavigate} />
  );
  return (row.presentation?.sections ?? []).map((section, index) => (
    <section key={index} aria-label={section.title}>
      <h3>{section.title}</h3>
      {blocksOf(section.groups).map((block, position) =>
        block[0].heading ? (
          <Collapse
            key={position}
            defaultActiveKey={[block[0].heading.id]}
            items={block.map((group) => ({
              key: group.heading.id,
              label: <TermTag term={group.heading} />,
              extra: group.total,
              children: entriesOf(group),
            }))}
          />
        ) : (
          <React.Fragment key={position}>{entriesOf(block[0])}</React.Fragment>
        ),
      )}
    </section>
  ));
}
