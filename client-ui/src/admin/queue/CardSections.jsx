import React from "react";
import { Alert, Collapse, Descriptions, Space, Typography } from "antd";
import { RowFields } from "./RowFields.jsx";
import { RowLink } from "./RowLink.jsx";
import { Icon, TermTag, alertType } from "./terms.jsx";

const { Paragraph, Text } = Typography;

/** How DAST asks a group to be shown first. */
const DISPLAY = { open: "open", closed: "closed", note: "note" };

/** One entry's facts, each under its own label; a lone text without one stands as a paragraph. */
function Facts({ run, facts, onNavigate }) {
  if (facts.length === 1 && !facts[0].label && !facts[0].links?.length)
    return <Paragraph>{facts[0].text}</Paragraph>;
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
            {(fact.links ?? []).map((link) => (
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

/** Neighbouring groups that fold share one block; a note, or a group without a heading, is a block of its own. */
const folds = (group) => group.heading && group.display !== DISPLAY.note;
const blocksOf = (groups) =>
  groups.reduce((blocks, group) => {
    const last = blocks.at(-1);
    if (folds(group) && last && folds(last[0])) last.push(group);
    else blocks.push([group]);
    return blocks;
  }, []);

/** The groups open at first: those DAST says. */
const openAtFirst = (block) =>
  block
    .filter((group) => group.display === DISPLAY.open)
    .map((group) => group.heading.id);

function Note({ heading, children }) {
  return (
    <Alert
      role="note"
      aria-label={heading.label}
      showIcon
      icon={<Icon name={heading.icon} />}
      type={alertType(heading)}
      message={<span title={heading.help}>{heading.label}</span>}
      description={children}
    />
  );
}

function Block({ block, contentOf }) {
  const [first] = block;
  if (first.heading && first.display === DISPLAY.note)
    return <Note heading={first.heading}>{contentOf(first)}</Note>;
  if (!first.heading) return contentOf(first);
  return (
    <Collapse
      defaultActiveKey={openAtFirst(block)}
      items={block.map((group) => ({
        key: group.heading.id,
        label: <TermTag term={group.heading} />,
        extra: group.total,
        children: contentOf(group),
      }))}
    />
  );
}

/** The sections DAST describes for a row's card, laid out in the order and grouping it gives. */
export function CardSections({ run, row, onNavigate }) {
  const contentOf = (group) => (
    <>
      <Entries
        run={run}
        entries={group.entries ?? []}
        onNavigate={onNavigate}
      />
      {group.row_fields && (
        <RowFields run={run} row={row} place={group.row_fields} />
      )}
    </>
  );
  return (row.presentation?.sections ?? []).map((section, index) => (
    <section
      key={index}
      className="card-section"
      aria-label={section.title || undefined}
    >
      {section.tags?.length > 0 && (
        <Space wrap>
          {section.tags.map((tag) => (
            <TermTag key={tag.id} term={tag} />
          ))}
        </Space>
      )}
      {section.title && <h3>{section.title}</h3>}
      {section.subtitle && <Text type="secondary">{section.subtitle}</Text>}
      {blocksOf(section.groups).map((block, position) => (
        <Block key={position} block={block} contentOf={contentOf} />
      ))}
    </section>
  ));
}
