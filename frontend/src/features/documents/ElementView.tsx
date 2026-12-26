import { Fragment, useState, type ReactNode } from 'react';

import { Button } from '../../components/Button';
import { Mark, useReveal } from '../../components/Mark';
import { count } from '../../lib/format';
import { langOf } from '../../lib/language';
import type { Highlight } from '../source/highlight';
import type { Range } from '../source/quote';
import type { Element } from './api';
import { Chart, Table } from './elementData';

const TEXT = 'whitespace-pre-wrap wrap-anywhere';

type Props = { element: Element; highlight?: Highlight };

/** One extracted element. All of it is untrusted text from a document. */
export function ElementView({ element, highlight }: Props) {
  const content = <Content element={element} highlight={highlight} />;
  return highlight?.kind === 'element' ? <MarkedElement>{content}</MarkedElement> : content;
}

function MarkedElement({ children }: { children: ReactNode }) {
  const ref = useReveal<HTMLDivElement>('start');
  return (
    <div ref={ref} data-marked className="border-l-2 border-evidence-edge bg-evidence px-3 py-2">
      {children}
    </div>
  );
}

function Content({ element, highlight }: Props) {
  const { kind, text } = element;
  if (kind === 'table') {
    const table = Table.safeParse(element.data);
    if (table.success) {
      return <Grid {...table.data} cells={highlight?.kind === 'cells' ? highlight : undefined} />;
    }
  }
  if (kind === 'chart') {
    const chart = Chart.safeParse(element.data);
    if (chart.success) return <ChartValues {...chart.data} text={text} />;
  }
  const shown =
    highlight?.kind === 'words' ? <MarkedText text={text} ranges={highlight.ranges} /> : text;
  const lang = langOf(text);
  if (kind === 'heading') {
    // Below the headings of the app itself.
    const level = Math.min(6, (element.heading_level ?? 1) + 2);
    return (
      <p
        lang={lang}
        role="heading"
        aria-level={level}
        className={`${TEXT} text-[1.15em] font-semibold`}
      >
        {shown}
      </p>
    );
  }
  if (kind === 'list_item') {
    return (
      <p lang={lang} className={`${TEXT} border-l-2 border-border pl-3`}>
        {shown}
      </p>
    );
  }
  if (kind === 'caption')
    return (
      <p lang={lang} className={`${TEXT} text-text-2`}>
        {shown}
      </p>
    );
  if (kind === 'figure') {
    return (
      <p className={`${TEXT} text-text-2`}>
        {text ? (
          <>
            Picture: <span lang={lang}>{shown}</span>
          </>
        ) : (
          'Picture'
        )}
      </p>
    );
  }
  return (
    <p lang={lang} className={TEXT}>
      {shown}
    </p>
  );
}

function MarkedText({ text, ranges }: { text: string; ranges: Range[] }) {
  return (
    <>
      {ranges.map(([start, end], i) => (
        <Fragment key={start}>
          {text.slice(ranges[i - 1]?.[1] ?? 0, start)}
          <Mark reveal={i === 0}>{text.slice(start, end)}</Mark>
        </Fragment>
      ))}
      {text.slice(ranges.at(-1)?.[1] ?? 0)}
    </>
  );
}

type GridProps = Table & { cells?: { row: number; columns: number[] } };
const ROWS = 100; // a table may have 5,000

function Grid({ caption, columns, rows, cells }: GridProps) {
  const [from, setFrom] = useState(cells ? Math.max(0, cells.row - ROWS / 2) : 0);
  const [to, setTo] = useState(from + ROWS);
  const left = rows.length - to;
  const cell = 'border border-border px-2 py-1 align-top whitespace-pre-wrap';
  return (
    <div className="space-y-2">
      {from > 0 && (
        <Button onClick={() => setFrom(Math.max(0, from - ROWS))}>
          Show earlier, {count(from, 'row')} above
        </Button>
      )}
      {/* Wide tables scroll in their own box, also with the keyboard. */}
      <div role="region" aria-label={caption || 'Table'} tabIndex={0} className="overflow-x-auto">
        <table className="border-collapse text-left">
          {caption && <caption className="pb-1 text-left text-text-2">{caption}</caption>}
          {columns.some(Boolean) && (
            <thead className="bg-muted">
              <tr>
                {columns.map((name, i) => (
                  <th key={i} scope="col" lang={langOf(name)} className={`${cell} font-medium`}>
                    {name}
                  </th>
                ))}
              </tr>
            </thead>
          )}
          <tbody>
            {rows.slice(from, to).map((row, i) => (
              <tr key={from + i}>
                {row.map((value, j) => (
                  <td key={j} lang={langOf(value)} className={cell}>
                    {cells?.row === from + i && cells.columns.includes(j) ? (
                      <Mark reveal={j === cells.columns[0]}>{value}</Mark>
                    ) : (
                      value
                    )}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {left > 0 && (
        <Button onClick={() => setTo(to + ROWS)}>Show more, {count(left, 'row')} left</Button>
      )}
    </div>
  );
}

function ChartValues({ caption, description, series, text }: Chart & { text: string }) {
  return (
    <div className="space-y-2">
      <p className={`${TEXT} text-text-2`}>Chart{caption ? `: ${caption}` : ''}</p>
      {(description || text) && <p className={TEXT}>{description || text}</p>}
      {series.map(({ name, points }, i) => (
        <Grid
          key={i}
          caption={name}
          columns={['Label', 'Value']}
          rows={points.map(([label, value]) => [label, value ?? 'not readable'])}
        />
      ))}
    </div>
  );
}
