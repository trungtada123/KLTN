import type { ReactNode } from "react";

import type { QueryClaim, NewsEvidence } from "../../types/api";
import { safeSourceUrl } from "../news/ClaimEvidence";

export type VerifiedCitationTarget = {
  sourceDocumentId: string;
  claimIndexes: number[];
};

type MarkdownAnswerProps = {
  text: string;
  citationClaims?: QueryClaim[];
  onCitation?: (target: VerifiedCitationTarget) => void;
};

type SourceReference = {
  sourceDocumentId: string;
  url: string;
};

function evidenceUrl(evidence: NewsEvidence): string | undefined {
  return safeSourceUrl(evidence.source_url ?? evidence.url ?? evidence.canonical_url);
}

/**
 * The news synthesizer numbers source_document_id values in claim/evidence
 * order. Its rules fallback numbers each claim's first evidence item, while
 * the validated LLM edit numbers every evidence item. Resolve both documented
 * formats and require the markdown URL to match the corresponding real source.
 */
export function resolveVerifiedCitationTarget(
  label: string,
  href: string,
  claims: QueryClaim[],
): VerifiedCitationTarget | undefined {
  const ordinalMatch = /^\s*(\d+)\s*\./.exec(label);
  const ordinal = ordinalMatch ? Number(ordinalMatch[1]) : NaN;
  const url = safeSourceUrl(href);
  if (!Number.isInteger(ordinal) || ordinal < 1 || !url) return undefined;

  const referencesFor = (evidenceForClaim: (claim: QueryClaim) => NewsEvidence[]) => {
    const references = new Map<string, SourceReference>();
    claims.forEach((claim) => {
      for (const evidence of evidenceForClaim(claim)) {
        const documentId = evidence.source_document_id;
        const sourceUrl = evidenceUrl(evidence);
        if (documentId && sourceUrl && !references.has(documentId)) {
          references.set(documentId, { sourceDocumentId: documentId, url: sourceUrl });
        }
      }
    });
    return [...references.values()];
  };

  const firstEvidenceReferences = referencesFor((claim) => claim.evidence?.slice(0, 1) ?? []);
  const allEvidenceReferences = referencesFor((claim) => claim.evidence ?? []);
  const matches = new Map<string, SourceReference>();
  for (const references of [firstEvidenceReferences, allEvidenceReferences]) {
    const reference = references[ordinal - 1];
    if (reference?.url === url) matches.set(reference.sourceDocumentId, reference);
  }

  // If two immutable source records could fit this label and URL, the link is
  // kept as a normal safe link instead of guessing which claim it represents.
  if (matches.size !== 1) return undefined;
  const sourceDocumentId = matches.keys().next().value as string | undefined;
  if (!sourceDocumentId) return undefined;

  const claimIndexes = claims.flatMap((claim, index) =>
    claim.evidence?.some((item) => item.source_document_id === sourceDocumentId) ? [index] : [],
  );
  return claimIndexes.length ? { sourceDocumentId, claimIndexes } : undefined;
}

function splitTableRow(line: string): string[] {
  const cells: string[] = [];
  let cell = "";
  let escaped = false;
  for (const character of line.trim().replace(/^\|/, "").replace(/\|$/, "")) {
    if (escaped) {
      cell += character;
      escaped = false;
    } else if (character === "\\") {
      escaped = true;
    } else if (character === "|") {
      cells.push(cell.trim());
      cell = "";
    } else {
      cell += character;
    }
  }
  if (escaped) cell += "\\";
  cells.push(cell.trim());
  return cells;
}

function isTableDivider(line: string): boolean {
  const cells = splitTableRow(line);
  return cells.length > 0 && cells.every((cell) => /^:?-{3,}:?$/.test(cell));
}

function renderInline(
  text: string,
  keyPrefix: string,
  citationClaims: QueryClaim[],
  onCitation?: MarkdownAnswerProps["onCitation"],
): ReactNode[] {
  const pattern = /\[([^\]]+)\]\((?:<([^>\s]+)>|([^\s)]+))(?:\s+["'][^"']*["'])?\s*\)|\*\*(.+?)\*\*|__(.+?)__|\*(.+?)\*|_(.+?)_|~~(.+?)~~|`([^`\n]+)`/g;
  const nodes: ReactNode[] = [];
  let cursor = 0;
  let match: RegExpExecArray | null;
  let part = 0;

  while ((match = pattern.exec(text))) {
    if (match.index > cursor) nodes.push(text.slice(cursor, match.index));
    const key = `${keyPrefix}-${part++}`;
    const label = match[1];
    if (label !== undefined) {
      const destination = match[2] ?? match[3] ?? "";
      const target = safeSourceUrl(destination);
      const citation = target && citationClaims.length
        ? resolveVerifiedCitationTarget(label, target, citationClaims)
        : undefined;
      if (match[0].startsWith("![")) {
        nodes.push(label);
      } else if (citation && onCitation) {
        nodes.push(
          <span className="markdown-citation-links" key={key}>
            <button
              className="markdown-citation"
              type="button"
              aria-label={`Mở nhận định liên quan: ${label}`}
              onClick={() => onCitation(citation)}
            >
              {label}
            </button>
            <a
              className="markdown-original-source"
              href={target}
              target="_blank"
              rel="noopener noreferrer"
              aria-label={`Mở bài báo gốc: ${label} (tab mới)`}
            >
              Bài báo gốc <span aria-hidden="true">↗</span>
            </a>
          </span>,
        );
      } else if (target) {
        nodes.push(
          <a key={key} href={target} target="_blank" rel="noopener noreferrer">
            {label}
          </a>,
        );
      } else {
        nodes.push(label);
      }
    } else if (match[4] !== undefined || match[5] !== undefined) {
      nodes.push(<strong key={key}>{match[4] ?? match[5]}</strong>);
    } else if (match[6] !== undefined || match[7] !== undefined) {
      nodes.push(<em key={key}>{match[6] ?? match[7]}</em>);
    } else if (match[8] !== undefined) {
      nodes.push(<del key={key}>{match[8]}</del>);
    } else if (match[9] !== undefined) {
      nodes.push(<code key={key}>{match[9]}</code>);
    }
    cursor = pattern.lastIndex;
  }

  if (cursor < text.length) nodes.push(text.slice(cursor));
  return nodes;
}

function renderBlocks(
  source: string,
  keyPrefix: string,
  citationClaims: QueryClaim[],
  onCitation?: MarkdownAnswerProps["onCitation"],
): ReactNode[] {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const nodes: ReactNode[] = [];
  let index = 0;
  let block = 0;
  const key = () => `${keyPrefix}-block-${block++}`;
  const inline = (value: string, id: string) => renderInline(value, id, citationClaims, onCitation);
  const startsBlock = (lineIndex: number) => {
    const line = lines[lineIndex] ?? "";
    return !line.trim()
      || /^\s*(```|~~~)/.test(line)
      || /^\s{0,3}#{1,6}\s+/.test(line)
      || /^\s{0,3}>/.test(line)
      || /^\s{0,3}(?:[-+*]|\d+[.)])\s+/.test(line)
      || /^\s{0,3}(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)
      || (line.includes("|") && isTableDivider(lines[lineIndex + 1] ?? ""));
  };

  while (index < lines.length) {
    const line = lines[index] ?? "";
    const trimmed = line.trim();
    if (!trimmed) {
      index += 1;
      continue;
    }

    const fence = /^\s{0,3}(```+|~~~+)(.*)$/.exec(line);
    if (fence) {
      const marker = fence[1]?.[0] ?? "`";
      const codeLines: string[] = [];
      index += 1;
      while (index < lines.length && !new RegExp(`^\\s{0,3}${marker}{3,}\\s*$`).test(lines[index] ?? "")) {
        codeLines.push(lines[index] ?? "");
        index += 1;
      }
      if (index < lines.length) index += 1;
      nodes.push(
        <pre key={key()}>
          <code>{codeLines.join("\n")}</code>
        </pre>,
      );
      continue;
    }

    const heading = /^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/.exec(line);
    if (heading) {
      const level = Math.min(6, (heading[1]?.length ?? 1) + 1);
      const Heading = (["h2", "h3", "h4", "h5", "h6"] as const)[level - 2] ?? "h6";
      nodes.push(<Heading key={key()}>{inline(heading[2] ?? "", `${keyPrefix}-heading-${index}`)}</Heading>);
      index += 1;
      continue;
    }

    if (/^\s{0,3}(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      nodes.push(<hr key={key()} />);
      index += 1;
      continue;
    }

    if (line.includes("|") && isTableDivider(lines[index + 1] ?? "")) {
      const headers = splitTableRow(line);
      const alignments = splitTableRow(lines[index + 1] ?? "").map((cell) =>
        cell.startsWith(":") && cell.endsWith(":") ? "center" : cell.endsWith(":") ? "right" : cell.startsWith(":") ? "left" : undefined,
      );
      index += 2;
      const rows: string[][] = [];
      while (index < lines.length && (lines[index] ?? "").includes("|") && (lines[index] ?? "").trim()) {
        rows.push(splitTableRow(lines[index] ?? ""));
        index += 1;
      }
      const tableKey = key();
      nodes.push(
        <div className="markdown-table-scroll" key={tableKey}>
          <table>
            <thead><tr>{headers.map((cell, cellIndex) => <th key={`${tableKey}-head-${cellIndex}`} style={alignments[cellIndex] ? { textAlign: alignments[cellIndex] } : undefined}>{inline(cell, `${tableKey}-head-${cellIndex}`)}</th>)}</tr></thead>
            <tbody>{rows.map((row, rowIndex) => <tr key={`${tableKey}-row-${rowIndex}`}>{headers.map((_, cellIndex) => <td key={`${tableKey}-cell-${rowIndex}-${cellIndex}`} style={alignments[cellIndex] ? { textAlign: alignments[cellIndex] } : undefined}>{inline(row[cellIndex] ?? "", `${tableKey}-cell-${rowIndex}-${cellIndex}`)}</td>)}</tr>)}</tbody>
          </table>
        </div>,
      );
      continue;
    }

    if (/^\s{0,3}>/.test(line)) {
      const quote: string[] = [];
      while (index < lines.length && /^\s{0,3}>/.test(lines[index] ?? "")) {
        quote.push((lines[index] ?? "").replace(/^\s{0,3}>\s?/, ""));
        index += 1;
      }
      nodes.push(<blockquote key={key()}>{renderBlocks(quote.join("\n"), `${keyPrefix}-quote-${index}`, citationClaims, onCitation)}</blockquote>);
      continue;
    }

    const listMatch = /^\s{0,3}([-+*]|\d+[.)])\s+/.exec(line);
    if (listMatch) {
      const ordered = /^\d/.test(listMatch[1] ?? "");
      const List = ordered ? "ol" : "ul";
      const listItems: ReactNode[] = [];
      const listKey = key();
      while (index < lines.length) {
        const itemMatch = /^\s{0,3}([-+*]|\d+[.)])\s+(.+)$/.exec(lines[index] ?? "");
        if (!itemMatch || /^\d/.test(itemMatch[1] ?? "") !== ordered) break;
        listItems.push(<li key={`${listKey}-item-${listItems.length}`}>{inline(itemMatch[2] ?? "", `${listKey}-item-${listItems.length}`)}</li>);
        index += 1;
      }
      nodes.push(<List key={listKey}>{listItems}</List>);
      continue;
    }

    const paragraph: string[] = [line.trim()];
    index += 1;
    while (index < lines.length && !startsBlock(index)) {
      paragraph.push((lines[index] ?? "").trim());
      index += 1;
    }
    nodes.push(<p key={key()}>{inline(paragraph.join(" "), `${keyPrefix}-paragraph-${index}`)}</p>);
  }

  return nodes;
}

export function MarkdownAnswer({ text, citationClaims = [], onCitation }: MarkdownAnswerProps) {
  return (
    <div className="markdown-answer">
      {renderBlocks(text, "answer", citationClaims, onCitation)}
    </div>
  );
}
