"use client";

import { useContext, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState, type RefObject } from "react";

import { ArticlePreviewModeContext } from "@/components/article-preview-viewport";
import { imageReason } from "@/lib/image-reason";
import { PREVIEW_NORMALIZATION_CSS, PREVIEW_PROFILES } from "@/lib/preview-profiles";
import type {
  ContentEditorBlock,
  ContentEditorDocument,
  EditableContentValue,
} from "@/lib/types";

type Props = EditorCallbacks & {
  contentRevision?: number;
  editable?: boolean;
  editorDocument?: ContentEditorDocument | null;
  flushEditsRef?: RefObject<(() => Promise<void>) | null>;
  onProofLoaded?: (bodyHash: string | null, conflict: boolean) => void;
  src: string;
  themeKey?: string;
  title: string;
};

export type PreviewEditTarget =
  | { kind: "title" }
  | { kind: "blocks"; blockIds: string[] };

export type InlineSaveState = "idle" | "editing" | "saving" | "saved" | "error";

type EditableGroup = {
  block?: ContentEditorBlock;
  elements: HTMLElement[];
  key: string;
  target: PreviewEditTarget;
};

type EditableSurface = "box" | "inline";

type EditorCallbacks = {
  onDraft?: (target: PreviewEditTarget, content: EditableContentValue) => () => void;
  onEditingChange?: (editing: boolean) => void;
  onCompositionChange?: (composing: boolean) => void;
  onSave?: (target: PreviewEditTarget, content: EditableContentValue) => Promise<void>;
  onSaveStateChange?: (state: InlineSaveState, message?: string) => void;
};

type InlineEdit = {
  group: EditableGroup;
  value: EditableContentValue;
  acknowledge?: () => void;
};

function withRetryToken(src: string, retry: number): string {
  if (!retry) return src;
  const [withoutHash, hash = ""] = src.split("#", 2);
  const separator = withoutHash.includes("?") ? "&" : "?";
  return `${withoutHash}${separator}preview_retry=${retry}${hash ? `#${hash}` : ""}`;
}

function previewHash(src: string): string {
  try {
    return new URL(src, "http://workbench.local").hash;
  } catch {
    return "";
  }
}

type ReadingAnchor = { selector: string; fraction: number; offset: number };

function readingAnchor(doc: Document, position: "top" | "center" = "top"): ReadingAnchor | null {
  const { scrollTop, clientHeight } = doc.documentElement;
  if (scrollTop <= 0 || !clientHeight) return null; // Keep the full opening visible.
  // Compare themes near the top, but keep the current passage centered
  // across different line wraps. Only measure on navigation, never on scroll.
  const line = position === "center" ? clientHeight / 2 : Math.min(144, clientHeight / 2);
  let nearest: ReadingAnchor | null = null;
  let distance = Infinity;
  for (const block of doc.querySelectorAll<HTMLElement>(
    "main > [data-editor-block-ids], main > .image-slot-anchor[id], main > .source-image-anchor[id]",
  )) {
    const { top, bottom, height } = block.getBoundingClientRect();
    if (!height || bottom <= 0 || top >= clientHeight) continue;
    const offset = Math.max(top, Math.min(line, bottom));
    const gap = Math.abs(line - offset);
    if (gap >= distance) continue;
    const ids = block.dataset.editorBlockIds;
    if (!ids && !block.id) continue;
    const selector = ids ? `[data-editor-block-ids="${CSS.escape(ids)}"]` : `#${CSS.escape(block.id)}`;
    nearest = { selector, fraction: (offset - top) / height, offset };
    distance = gap;
    if (!gap) break;
  }
  return nearest;
}

const PROOF_FONT_SCALE = PREVIEW_PROFILES.proof.font_scale;
const inlineEditorCleanups = new WeakMap<Document, () => void>();
const inlineEditorFlushers = new WeakMap<Document, () => Promise<void>>();
// Text-only saves replace the iframe body in place, so location.pathname alone
// may describe an older proof. A cross-window refresh must not bind an old DOM
// to the new editor revision while navigation is still in progress.
const proofUrls = new WeakMap<Document, URL>();

function normalizedText(value: string): string {
  return value.replace(/\u00a0/g, " ").replace(/\s+/g, " ").trim();
}

function renderedText(value: string): string {
  return normalizedText(
    value
      .replace(/\*\*([^*]+)\*\*/g, "$1")
      .replace(/__([^_]+)__/g, "$1")
      .replace(/\[([^\]]+)]\([^)]+\)/g, "$1")
      .replace(/\\([\\`*_[\]{}()#+\-.!])/g, "$1"),
  );
}

function overlapsField(node: Node, used: Set<HTMLElement>): boolean {
  for (const field of used) {
    if (node.contains(field) || field.contains(node)) return true;
  }
  return false;
}

const INLINE_EDITABLE_TAGS = new Set([
  "A",
  "B",
  "BR",
  "CODE",
  "EM",
  "I",
  "MARK",
  "S",
  "SMALL",
  "SPAN",
  "STRONG",
  "SUB",
  "SUP",
  "U",
]);

function isInlineEditableNode(node: Node): boolean {
  return node.nodeType === 3
    || (node.nodeType === 1 && INLINE_EDITABLE_TAGS.has((node as HTMLElement).tagName));
}

function createInlineFragment(parent: HTMLElement): HTMLElement {
  const wrapper = parent.ownerDocument.createElement("span");
  wrapper.dataset.workbenchInlineFragment = "";
  wrapper.dataset.workbenchInlineFrame = parent.tagName === "BLOCKQUOTE" ? "block" : "inline";
  return wrapper;
}

// Bind the editable range outside a link, emphasis or escape. Binding to an
// inner STRONG would silently discard the surrounding syntax on the next save.
const INLINE_SOURCE_CONTAINER = "a[href],em,[data-inline-literal]";

function wrapMatchingInlineRun(
  root: HTMLElement, value: string, used: Set<HTMLElement>, before?: HTMLElement,
): HTMLElement | null {
  const expected = renderedText(value);
  if (!expected) return null;
  const parents = [root, ...Array.from(root.querySelectorAll<HTMLElement>("*"))]
    .filter((element) => !element.closest("[data-theme-static]") && !element.closest(INLINE_SOURCE_CONTAINER));

  for (const parent of parents) {
    const children = Array.from(parent.childNodes);
    for (const child of children) {
      if (child.nodeType !== 3 || overlapsField(child, used)) continue;
      const text = child.textContent ?? "";
      // A fixed prefix may leave a bare text sibling before a later, equally
      // worded STRONG. Do not let a substring of a longer label win this tie.
      if (before && (normalizedText(text) !== expected
        || !(child.compareDocumentPosition(before) & Node.DOCUMENT_POSITION_FOLLOWING))) continue;
      const needle = [value, expected].find((candidate) => candidate && text.includes(candidate));
      if (!needle) continue;
      const start = text.indexOf(needle);
      const matched = (child as Text).splitText(start);
      matched.splitText(needle.length);
      const wrapper = createInlineFragment(parent);
      parent.insertBefore(wrapper, matched);
      wrapper.appendChild(matched);
      return wrapper;
    }
    if (before) continue;
    for (let start = 0; start < children.length; start += 1) {
      if (!isInlineEditableNode(children[start])) continue;
      let combined = "";
      let source = "";
      for (let end = start; end < children.length; end += 1) {
        const node = children[end];
        if (!isInlineEditableNode(node) || overlapsField(node, used)) break;
        combined += node.nodeName === "BR" ? "\n" : (node.textContent ?? "");
        source += markdownFromNode(node);
        const normalized = normalizedText(combined);
        if (source === value || normalized === expected) {
          const wrapper = createInlineFragment(parent);
          parent.insertBefore(wrapper, children[start]);
          children.slice(start, end + 1).forEach((child) => wrapper.appendChild(child));
          return wrapper;
        }
        if (normalized.length > expected.length && !value.startsWith(source)) break;
      }
    }
  }
  return null;
}

function findTextElement(root: HTMLElement, value: string, used: Set<HTMLElement>): HTMLElement | null {
  const expected = renderedText(value);
  if (!expected) return null;
  const allowed = new Set(["P", "STRONG", "H1", "H2", "H3", "H4", "H5", "H6", "LI", "TD", "TH", "BLOCKQUOTE", "SPAN"]);
  const candidates = [root, ...Array.from(root.querySelectorAll<HTMLElement>("p,strong,h1,h2,h3,h4,h5,h6,li,td,th,blockquote,span"))]
    .filter((element) => !overlapsField(element, used) && allowed.has(element.tagName))
    .filter((element) => !element.closest("[data-theme-static]") && !element.closest(INLINE_SOURCE_CONTAINER))
    .filter((element) => (element.querySelector(INLINE_SOURCE_CONTAINER) && editableValue(element, value) === value)
      || normalizedText(element.textContent ?? "") === expected
      || (value.includes("\n") && element.querySelector("br") !== null
        && renderedText(markdownFromNode(element)) === expected));
  // Preserve occurrence order across siblings. Prefer a more specific child
  // only inside the first match, never a deeper STRONG in a later occurrence.
  const first = candidates[0];
  if (!first) return wrapMatchingInlineRun(root, value, used);
  if (first.tagName === "STRONG" && !value.startsWith("**")) {
    return wrapMatchingInlineRun(root, value, used, first) ?? first;
  }
  const sameRun = candidates.filter(candidate => first.contains(candidate));
  return sameRun.find(candidate => candidate.hasAttribute("data-theme-field")) ?? sameRun[sameRun.length - 1];
}

function markdownFromNode(node: Node): string {
  if (node.nodeType === 3) return (node.textContent ?? "").replace(/\u00a0/g, " ");
  if (node.nodeType !== 1) return "";
  const element = node as HTMLElement;
  if (element.tagName === "BR") return "\n";
  const content = markdownChildren(element);
  if (element.hasAttribute("data-inline-literal")) {
    // A user can type into an escape span; escape only the literal characters.
    return content.replace(/[\\*]/g, "\\$&");
  }
  if (element.matches("strong,b")) {
    // The renderer accepts inline emphasis, not a marker spanning a line break.
    return content.replace(/[^\n]+/g, "**$&**");
  }
  if (element.matches("em,i")) return content.replace(/[^\n]+/g, "*$&*");
  if (element.matches("a[href]")) {
    return content.replace(/[^\n]+/g, line => `[${line}](${element.getAttribute("href")})`);
  }
  return content;
}

function markdownChildren(element: HTMLElement): string {
  // Chromium can mix an unwrapped first line, DIV/P rows and inline BRs in
  // one editing host. A lone BR in an empty row is just a caret placeholder.
  const lines: string[] = [];
  let inline: string | undefined;
  for (const child of Array.from(element.childNodes)) {
    if (child.nodeName === "DIV" || child.nodeName === "P") {
      if (inline !== undefined) lines.push(inline);
      inline = undefined;
      lines.push(markdownFromNode(child));
    } else if (!(child.nodeName === "BR" && child === element.lastChild
      && element.isContentEditable && element.matches("div,p"))) {
      inline = (inline ?? "") + markdownFromNode(child);
    }
  }
  if (inline !== undefined) lines.push(inline);
  return lines.join("\n");
}

function editableValue(element: HTMLElement, original: string): string {
  // Discovery can bind directly to STRONG when the entire source is emphasized.
  // Theme headings may also use STRONG, but have no source emphasis markers.
  const content = element.matches("strong,b") && /^\*\*.+\*\*$/.test(original)
    ? markdownFromNode(element)
    : markdownChildren(element);
  return content.replace(/\r/g, "").trim();
}

function groupValue(group: EditableGroup): EditableContentValue {
  if (!group.block) return editableValue(group.elements[0], "");
  if (typeof group.block.content === "string") return editableValue(group.elements[0], group.block.content);
  if (group.block.type === "table" && group.block.content.every(Array.isArray)) {
    const rows = group.block.content as string[][];
    let cursor = 0;
    return rows.map((row) => row.map(cell => editableValue(group.elements[cursor++], cell)));
  }
  return (group.block.content as string[]).map((value, i) => {
    const field = group.elements[i];
    const edited = editableValue(field, value);
    // Old proofs display a citation label and its domain but have no anchor.
    // Reconstruct only the target from this row, never the decorative domain.
    if (group.block?.type === "reference_list" && !field.querySelector("a") && !edited.includes("](")) {
      const link = /^\[[^\]]+\](\(https?:\/\/.+\))$/i.exec(value);
      if (link && edited) return `[${edited}]${link[1]}`;
    }
    return edited;
  });
}

function labelForGroup(group: EditableGroup, index: number): string {
  if (!group.block) return "直接编辑文章标题";
  const suffix = group.elements.length > 1 ? `第 ${index + 1} 项` : "";
  const labels: Record<ContentEditorBlock["type"], string> = {
    heading: "小标题",
    paragraph: "正文段落",
    quote: "引用内容",
    source: "来源说明",
    ordered_list: "编号列表",
    unordered_list: "项目列表",
    reference_list: "参考来源",
    table: "表格内容",
  };
  return `直接编辑${labels[group.block.type]}${suffix}`;
}

function findIndexedEditorFields(wrapper: HTMLElement, block: ContentEditorBlock, count: number): HTMLElement[] | null {
  const wrapperType = wrapper.dataset.editorBlockType;
  if (wrapperType === "reference_list" && block.type === "reference_list") {
    const rows = wrapper.querySelectorAll<HTMLElement>('[data-content-role="reference-item"]');
    if (rows.length !== count) return [];
    const fields: HTMLElement[] = [];
    for (const [i, row] of Array.from(rows).entries()) {
      const field = findTextElement(row, (block.content as string[])[i], new Set());
      if (!field) return [];
      fields.push(field);
    }
    return fields;
  }
  if (wrapperType === "table" && block.type === "table" && Array.isArray(block.content)
      && block.content.every(Array.isArray)) {
    // Address native cells by row and column. Text search cannot distinguish
    // repeated values, or find an intentionally empty first/last cell.
    const table = wrapper.matches("table") ? wrapper as HTMLTableElement : wrapper.querySelector("table");
    const values = block.content as string[][];
    if (!table || table.rows.length !== values.length) return null;
    const fields: HTMLElement[] = [];
    for (const [i, row] of Array.from(table.rows).entries()) {
      if (row.cells.length !== values[i].length) return null;
      for (const [j, cell] of Array.from(row.cells).entries()) {
        if (renderedText(markdownChildren(cell)) !== renderedText(values[i][j])) return null;
        fields.push(cell);
      }
    }
    return fields;
  }
  const kind = wrapperType === "component:logic_path"
    ? "step"
    : wrapperType === block.type && (block.type === "ordered_list" || block.type === "unordered_list")
      ? "list"
      : null;
  if (!kind) return null;
  const refAttribute = `data-editor-${kind}-ref`;
  const marked = wrapper.querySelectorAll<HTMLElement>(`[${refAttribute}]`);
  if (!marked.length) return null; // Already saved previews keep the legacy discovery path.
  const fields = new Map<string, HTMLElement>();
  marked.forEach((element) => {
    const key = element.getAttribute(refAttribute);
    if (key && !fields.has(key)) fields.set(key, element);
  });
  const result: HTMLElement[] = [];
  for (let index = 0; index < count; index += 1) {
    const key = typeof block.content === "string" ? block.block_id : `${block.block_id}:item:${index}`;
    const element = fields.get(key);
    if (!element) return []; // A partial list cannot round-trip the entire source block.
    result.push(element);
  }
  if (kind === "list") return result;
  return result.map((element) => {
    const prefix = element.querySelector<HTMLElement>(":scope > [data-editor-step-prefix]");
    if (!prefix) return element;
    const tail = prefix.nextSibling;
    if (tail === null) return element;
    if (tail instanceof element.ownerDocument.defaultView!.HTMLElement && tail.hasAttribute("data-workbench-inline-fragment")) return tail;
    // Some layouts place a fixed marker inside the text host. Keep that
    // prefix out of the editable value, without changing delivery HTML.
    const fragment = createInlineFragment(element);
    prefix.after(fragment);
    while (fragment.nextSibling) fragment.appendChild(fragment.nextSibling);
    return fragment;
  });
}

function discoverEditableGroups(document: Document, editorDocument: ContentEditorDocument): EditableGroup[] {
  const groups: EditableGroup[] = [];
  const title = document.querySelector<HTMLElement>("[data-editor-title='true']");
  if (title) groups.push({ elements: [title], key: "title", target: { kind: "title" } });

  const wrappers = Array.from(document.querySelectorAll<HTMLElement>("[data-editor-block-ids]"));
  const wrapperByBlock = new Map<string, HTMLElement>();
  wrappers.forEach((wrapper) => {
    (wrapper.dataset.editorBlockIds ?? "").split(",").filter(Boolean).forEach((blockId) => {
      wrapperByBlock.set(blockId, wrapper);
    });
  });

  const usedByWrapper = new WeakMap<HTMLElement, Set<HTMLElement>>();
  editorDocument.blocks.forEach((block) => {
    const wrapper = wrapperByBlock.get(block.block_id);
    if (!wrapper) return;
    const used = usedByWrapper.get(wrapper) ?? new Set<HTMLElement>();
    usedByWrapper.set(wrapper, used);
    const values = typeof block.content === "string"
      ? [block.content]
      : block.type === "table" && block.content.every(Array.isArray)
        ? (block.content as string[][]).flat()
        : block.content as string[];
    const stableFields = findIndexedEditorFields(wrapper, block, values.length);
    const elements: HTMLElement[] = stableFields ?? [];
    if (stableFields === null) {
      for (const value of values) {
        const element = findTextElement(wrapper, value, used);
        if (!element) return;
        used.add(element);
        elements.push(element);
      }
    }
    if (elements.length === values.length) {
      groups.push({
        block,
        elements,
        key: `block:${block.block_id}`,
        target: { kind: "blocks", blockIds: [block.block_id] },
      });
    }
  });
  return groups;
}

function editableSurfaceFor(element: HTMLElement): EditableSurface {
  if (element.dataset.workbenchInlineFrame === "inline") return "inline";
  if (element.dataset.workbenchInlineFrame === "block") return "box";
  const display = element.ownerDocument.defaultView?.getComputedStyle(element).display;
  return display === "inline" ? "inline" : "box";
}

function recordEditorContractCoverage(
  document: Document,
  editorDocument: ContentEditorDocument,
  groups: EditableGroup[],
): void {
  const mappedBlockIds = new Set(
    groups.flatMap((group) => group.block ? [group.block.block_id] : []),
  );
  const missingBlockIds = editorDocument.blocks
    .filter((block) => !(block.type === "heading" && block.level === 1))
    .map((block) => block.block_id)
    .filter((blockId) => !mappedBlockIds.has(blockId));
  const titleMapped = groups.some((group) => group.target.kind === "title");
  const coverageComplete = titleMapped && missingBlockIds.length === 0;
  document.documentElement.dataset.workbenchEditorContract = coverageComplete ? "complete" : "incomplete";
  if (missingBlockIds.length) {
    document.documentElement.dataset.workbenchEditorMissingBlocks = missingBlockIds.join(",");
  } else {
    delete document.documentElement.dataset.workbenchEditorMissingBlocks;
  }
  if (!coverageComplete) {
    console.warn("[workbench-editor-contract] Editable content coverage is incomplete.", {
      missingBlockIds,
      titleMapped,
    });
  }
}

function installInlineEditor(document: Document, editorDocument: ContentEditorDocument, callbacks: EditorCallbacks): () => void {
  const groups = discoverEditableGroups(document, editorDocument);
  recordEditorContractCoverage(document, editorDocument, groups);
  const groupByElement = new Map<HTMLElement, EditableGroup>();
  const timers = new Map<string, number>();
  const pending = new Map<string, InlineEdit>();
  const saveFailures = new Map<string, InlineEdit & { message: string }>();
  let sequence = Promise.resolve();
  let saving = 0;
  let focusGeneration = 0;
  let disposed = false;
  let composing: EditableGroup | undefined;

  const report = (state: InlineSaveState, message?: string) => {
    if (!disposed) callbacks.onSaveStateChange?.(state, message);
  };

  const runSave = (edit: InlineEdit) => {
    const { group, value } = edit;
    pending.delete(group.key);
    saving += 1;
    report("saving");
    sequence = sequence
      .catch(() => undefined)
      .then(() => callbacks.onSave?.(group.target, value))
      .then(() => {
        edit.acknowledge?.();
        saveFailures.delete(group.key);
      })
      .catch((reason: Error) => {
        const message = reason.message || "自动保存失败";
        saveFailures.set(group.key, { ...edit, message });
      })
      .finally(() => {
        saving -= 1;
        const failure = saveFailures.values().next().value?.message;
        if (saving) report("saving");
        else if (pending.size) report("editing");
        else if (failure) report("error", failure);
        else report("saved");
      });
  };

  const scheduleSave = (group: EditableGroup) => {
    const value = groupValue(group);
    const edit = { group, value, acknowledge: callbacks.onDraft?.(group.target, value) };
    pending.set(group.key, edit);
    const existing = timers.get(group.key);
    if (existing !== undefined) window.clearTimeout(existing);
    report("editing");
    timers.set(group.key, window.setTimeout(() => {
      timers.delete(group.key);
      runSave(edit);
    }, 650));
  };

  const flushPending = async () => {
    const queued = Array.from(pending.values());
    timers.forEach((timer) => window.clearTimeout(timer));
    timers.clear();
    queued.forEach(runSave);
    await sequence;
  };

  inlineEditorFlushers.set(document, async () => {
    if (composing) throw new Error("请先完成输入法选字");
    const generation = focusGeneration;
    // Let a newer in-flight value settle before retrying an older failed value.
    await sequence;
    const retrying = saveFailures.size > 0;
    for (const [key, edit] of saveFailures) {
      if (!pending.has(key)) pending.set(key, edit);
    }
    await flushPending();
    const failure = saveFailures.values().next().value?.message;
    if (failure) throw new Error(failure);
    // A failed blur keeps the preview pinned to protect the unsaved DOM.
    // Retrying from the toolbar won't cause another blur to release it.
    if (retrying && !disposed && generation === focusGeneration && !document.hasFocus()
        && !composing && !pending.size && !saving) callbacks.onEditingChange?.(false);
  });

  groups.forEach((group) => {
    group.elements.forEach((element, index) => {
      element.contentEditable = "true";
      element.spellcheck = false;
      element.dataset.workbenchInlineEditor = group.key;
      element.dataset.workbenchEditSurface = editableSurfaceFor(element);
      if (group.block) element.dataset.workbenchInlineBlockId = group.block.block_id;
      element.setAttribute("aria-label", labelForGroup(group, index));
      element.setAttribute("role", "textbox");
      element.tabIndex = 0;
      groupByElement.set(element, group);
    });
  });

  const onFocusIn = (event: Event) => {
    const target = (event.target as Element | null)?.closest?.("[data-workbench-inline-editor]") as HTMLElement | null;
    if (!target) return;
    focusGeneration += 1;
    callbacks.onEditingChange?.(true);
  };
  const onFocusOut = () => {
    const generation = ++focusGeneration;
    window.setTimeout(async () => {
      const stillLeaving = () => !disposed && generation === focusGeneration
        && !(document.hasFocus() && document.activeElement?.closest("[data-workbench-inline-editor]"));
      if (!stillLeaving()) return;
      await flushPending();
      if (!stillLeaving()) return;
      const failure = saveFailures.values().next().value?.message;
      if (failure) report("error", failure);
      else {
        callbacks.onEditingChange?.(false);
      }
    }, 0);
  };
  const inputGroup = (event: Event) => {
    const target = (event.target as Element | null)?.closest?.("[data-workbench-inline-editor]") as HTMLElement | null;
    return target ? groupByElement.get(target) : undefined;
  };
  const onCompositionStart = (event: CompositionEvent) => {
    composing = inputGroup(event);
    if (!composing) return;
    callbacks.onCompositionChange?.(true);
    window.clearTimeout(timers.get(composing.key));
    timers.delete(composing.key);
  };
  const onCompositionEnd = (event: CompositionEvent) => {
    const group = inputGroup(event);
    composing = undefined;
    callbacks.onCompositionChange?.(false);
    if (group) scheduleSave(group);
  };
  const onInput = (event: Event) => {
    const group = inputGroup(event);
    if (group === composing || (event as InputEvent).isComposing) return;
    if (group) scheduleSave(group);
  };
  const onPaste = (event: ClipboardEvent) => {
    const target = (event.target as Element | null)?.closest?.("[data-workbench-inline-editor]");
    if (!target) return;
    event.preventDefault();
    document.execCommand("insertText", false, event.clipboardData?.getData("text/plain") ?? "");
  };
  const onClick = (event: Event) => {
    const target = (event.target as Element | null)?.closest?.("[data-workbench-inline-editor]");
    if (target && (event.target as Element | null)?.closest?.("a")) event.preventDefault();
  };
  const onKeyDown = (event: KeyboardEvent) => {
    if (composing || event.isComposing || event.keyCode === 229) return;
    const target = (event.target as Element | null)?.closest?.("[data-workbench-inline-editor]") as HTMLElement | null;
    if (!target) return;
    const group = groupByElement.get(target);
    if (event.key === "Escape") {
      event.preventDefault();
      target.blur();
    }
    if (event.key === "Enter" && !event.shiftKey && (!group?.block || group.block.type === "heading")) {
      event.preventDefault();
      target.blur();
    }
  };

  document.addEventListener("focusin", onFocusIn);
  document.addEventListener("focusout", onFocusOut);
  document.addEventListener("input", onInput);
  document.addEventListener("compositionstart", onCompositionStart);
  document.addEventListener("compositionend", onCompositionEnd);
  document.addEventListener("paste", onPaste);
  document.addEventListener("click", onClick);
  document.addEventListener("keydown", onKeyDown);

  return () => {
    inlineEditorFlushers.delete(document);
    const runtimeFragments = Array.from(
      document.querySelectorAll<HTMLElement>("[data-workbench-inline-fragment]"),
    );
    const queued = Array.from(pending.values());
    timers.forEach((timer) => window.clearTimeout(timer));
    timers.clear();
    queued.forEach(runSave);
    if (composing) callbacks.onCompositionChange?.(false);
    callbacks.onEditingChange?.(false);
    disposed = true;
    document.removeEventListener("focusin", onFocusIn);
    document.removeEventListener("focusout", onFocusOut);
    document.removeEventListener("input", onInput);
    document.removeEventListener("compositionstart", onCompositionStart);
    document.removeEventListener("compositionend", onCompositionEnd);
    document.removeEventListener("paste", onPaste);
    document.removeEventListener("click", onClick);
    document.removeEventListener("keydown", onKeyDown);
    groups.forEach((group) => group.elements.forEach((element) => {
      element.removeAttribute("contenteditable");
      element.removeAttribute("data-workbench-inline-editor");
      element.removeAttribute("data-workbench-inline-block-id");
      element.removeAttribute("data-workbench-edit-surface");
      element.removeAttribute("aria-label");
      element.removeAttribute("role");
      element.removeAttribute("tabindex");
    }));
    runtimeFragments.forEach((fragment) => {
      fragment.replaceWith(...Array.from(fragment.childNodes));
    });
    delete document.documentElement.dataset.workbenchEditorContract;
    delete document.documentElement.dataset.workbenchEditorMissingBlocks;
  };
}

function applyWorkbenchPreviewProfile(
  frame: HTMLIFrameElement,
  mode: "proof" | "mobile",
  editable: boolean,
  editorDocument: ContentEditorDocument | null | undefined,
  callbacks: EditorCallbacks,
) {
  let document: Document | null;
  try {
    document = frame.contentDocument;
  } catch {
    return;
  }
  if (!document?.documentElement) return;
  const proof = proofUrls.get(document) ?? new URL(document.location.href);
  editable = editable && !!editorDocument
    && new URL(editorDocument.preview_url, window.location.href).pathname === proof.pathname
    && proof.searchParams.get("expected_body_hash") === editorDocument.delivery_guard?.body_hash;

  let normalization = document.querySelector<HTMLStyleElement>("style[data-workbench-preview-normalization]");
  if (!normalization) {
    normalization = document.createElement("style");
    normalization.dataset.workbenchPreviewNormalization = "";
    normalization.textContent = PREVIEW_NORMALIZATION_CSS;
    document.head?.append(normalization);
  }

  document.documentElement.dataset.workbenchPreviewMode = mode;
  document.documentElement.dataset.workbenchEditable = editable && mode === "proof" ? "true" : "false";
  // Stored previews include the raw slot reason. Only touch its leading text
  // node, preserving inline formatting, author text and materialized images.
  document.querySelectorAll(".image-slot-anchor[data-image-caption] > p:last-child").forEach((description) => {
    const text = description.firstChild;
    if (text?.nodeType !== Node.TEXT_NODE || !text.nodeValue) return;
    const display = imageReason(text.nodeValue);
    if (display !== text.nodeValue) text.nodeValue = display;
  });

  let editorStyle = document.querySelector<HTMLStyleElement>("style[data-workbench-editor-style]");
  if (!editorStyle) {
    editorStyle = document.createElement("style");
    editorStyle.dataset.workbenchEditorStyle = "";
    editorStyle.textContent = `
      html[data-workbench-editable="true"] { --workbench-editor-hover:rgba(143,214,206,.10); --workbench-editor-focus:rgba(143,214,206,.18); }
      html[data-workbench-editable="true"] [data-workbench-inline-editor] { cursor:text; caret-color:#117C73; transition:outline-color .16s ease, background-color .16s ease, box-shadow .16s ease; }
      html[data-workbench-editable="true"] [data-workbench-edit-surface="box"]:hover { outline:2px solid rgba(17,124,115,.48); outline-offset:4px; background-color:var(--workbench-editor-hover)!important; }
      html[data-workbench-editable="true"] [data-workbench-edit-surface="box"]:focus { outline:2px solid #117C73; outline-offset:4px; background-color:var(--workbench-editor-focus)!important; box-shadow:0 0 0 5px rgba(143,214,206,.12); }
      html[data-workbench-editable="true"] [data-workbench-inline-frame="block"] { display:block; }
      html[data-workbench-editable="true"] [data-workbench-edit-surface="inline"]:hover,
      html[data-workbench-editable="true"] [data-workbench-edit-surface="inline"]:focus { outline:none!important; background-color:transparent!important; box-shadow:none!important; }
      html[data-workbench-editable="true"] *:has(> [data-workbench-edit-surface="inline"]:hover) { outline:2px solid rgba(17,124,115,.48); outline-offset:4px; background-color:var(--workbench-editor-hover)!important; }
      html[data-workbench-editable="true"] *:has(> [data-workbench-edit-surface="inline"]:focus) { outline:2px solid #117C73; outline-offset:4px; background-color:var(--workbench-editor-focus)!important; box-shadow:0 0 0 5px rgba(143,214,206,.12); }
      html[data-workbench-editable="true"] [data-workbench-inline-editor]::selection,
      html[data-workbench-editable="true"] [data-workbench-inline-editor] *::selection { background:#BFE9E3; color:#102421; }
    `;
    document.head?.append(editorStyle);
  }

  inlineEditorCleanups.get(document)?.();
  inlineEditorCleanups.delete(document);
  if (editable && mode === "proof" && editorDocument && callbacks.onSave) {
    const cleanup = installInlineEditor(document, editorDocument, callbacks);
    inlineEditorCleanups.set(document, cleanup);
  }

  document.querySelectorAll<HTMLElement>("[style]").forEach((element) => {
    if (!element.dataset.workbenchOriginalFontSize) {
      const original = element.style.fontSize;
      if (!original || !original.endsWith("px")) return;
      element.dataset.workbenchOriginalFontSize = original;
    }
    const original = element.dataset.workbenchOriginalFontSize;
    if (!original) return;
    if (mode === "proof") {
      const pixels = Number.parseFloat(original);
      element.style.fontSize = pixels > 0 ? `${Math.round(pixels * PROOF_FONT_SCALE * 100) / 100}px` : original;
    } else {
      element.style.fontSize = original;
    }
  });
}

export function ResilientPreviewFrame({
  contentRevision,
  editable = false,
  editorDocument,
  flushEditsRef,
  onDraft,
  onEditingChange,
  onCompositionChange,
  onProofLoaded,
  onSave,
  onSaveStateChange,
  src,
  themeKey,
  title,
}: Props) {
  const { mode: previewMode, capturePosition, locateBlock } = useContext(ArticlePreviewModeContext);
  const currentMode = useRef(previewMode);
  currentMode.current = previewMode;
  const [navigationSrc, setNavigationSrc] = useState(src);
  const previousRequest = useRef({ src, contentRevision, themeKey });
  const editingRef = useRef(false);
  const readyProof = useRef<(() => void) | null>(null);
  const [retry, setRetry] = useState(0);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const retryRef = useRef(0);
  const loadVersionRef = useRef(0);
  const frameRef = useRef<HTMLIFrameElement>(null);
  const lastScrollTopRef = useRef(0);
  const restoreScrollTopRef = useRef<number | null>(null);
  const readingAnchorRef = useRef<ReadingAnchor | null>(null);
  const previousSrcRef = useRef(src);
  const scrollCleanupRef = useRef<(() => void) | null>(null);
  const editorDocumentRef = useRef(editorDocument);
  const callbacksRef = useRef<EditorCallbacks>({ onEditingChange, onSave, onSaveStateChange });
  editorDocumentRef.current = editorDocument;
  callbacksRef.current = {
    onDraft,
    onCompositionChange,
    onEditingChange: (editing) => {
      editingRef.current = editing;
      if (!editing) captureFrameScroll();
      onEditingChange?.(editing);
      if (!editing) queueMicrotask(() => readyProof.current?.());
    },
    onSave,
    onSaveStateChange,
  };

  useLayoutEffect(() => {
    const previous = previousRequest.current;
    previousRequest.current = { src, contentRevision, themeKey };
    if (previous.src === src) return;
    const frame = frameRef.current;
    const doc = frame?.contentDocument;
    const target = new URL(src, window.location.href);
    const themeChanged = themeKey && previous.themeKey && previous.themeKey !== themeKey;
    // Refreshing the editor can append expected_body_hash before the initial
    // iframe navigation completes. The checked URL still targets this proof.
    if (themeChanged || target.hash || target.pathname !== new URL(previous.src, window.location.href).pathname) {
      readingAnchorRef.current = themeChanged && doc && !target.hash ? readingAnchor(doc) : null;
    }
    // Only a text edit in this same proof is eligible. Theme changes, image
    // actions, retries and explicit anchor navigation retain the native loader.
    if (themeChanged || !frame || !doc?.documentElement.dataset.workbenchPreviewMode || !editable
      || !contentRevision || contentRevision === previous.contentRevision
      || previewHash(src) !== previewHash(previous.src)
      || target.origin !== window.location.origin
      || !/^\/api\/v1\/render-artifacts\/[^/]+\/content$/.test(target.pathname)) {
      setNavigationSrc(src);
      return;
    }
    const abort = new AbortController();
    function whenIdle(commit: () => void) {
      if (abort.signal.aborted) return;
      readyProof.current = () => {
        if (editingRef.current || abort.signal.aborted) return;
        readyProof.current = null;
        // An older response may arrive while the next edit is being saved.
        if (frame?.contentDocument === doc && editorDocumentRef.current?.revision === contentRevision) commit();
      };
      readyProof.current();
    }
    void fetch(target, { signal: abort.signal, mode: "same-origin", redirect: "error" })
      .then(async (response) => {
        if (!response.ok || !response.headers.get("content-type")?.includes("text/html")) throw Error();
        const next = new DOMParser().parseFromString(await response.text(), "text/html");
        whenIdle(() => {
          const scroll = readFrameScrollTop(frame);
          inlineEditorCleanups.get(doc)?.();
          inlineEditorCleanups.delete(doc);
          const body = doc.importNode(next.body, true);
          // Keep decoded original images (and their intrinsic layout sizes)
          // when a text-only edit replaces surrounding article markup.
          const images = Array.from(doc.images);
          body.querySelectorAll("img").forEach((image) => {
            const i = images.findIndex(old => old.isEqualNode(image));
            if (i !== -1) image.replaceWith(images.splice(i, 1)[0]);
          });
          doc.body.replaceWith(body);
          doc.title = next.title;
          proofUrls.set(doc, target);
          applyWorkbenchPreviewProfile(frame, currentMode.current, editable, editorDocumentRef.current, callbacksRef.current);
          restoreFrameScroll(frame, scroll);
          onProofLoaded?.(target.searchParams.get("expected_body_hash"), false);
        });
      })
      .catch(() => whenIdle(() => setNavigationSrc(src)));
    return () => {
      abort.abort();
      readyProof.current = null;
    };
  }, [src, contentRevision, editable, themeKey]);

  useLayoutEffect(() => {
    const previousSrc = previousSrcRef.current;
    if (previousSrc !== navigationSrc) {
      const previousHash = previewHash(previousSrc);
      const nextHash = previewHash(navigationSrc);
      const intentionalAnchorNavigation = Boolean(nextHash && nextHash !== previousHash);
      restoreScrollTopRef.current = intentionalAnchorNavigation ? null : lastScrollTopRef.current;
      previousSrcRef.current = navigationSrc;
    }
    loadVersionRef.current += 1;
    retryRef.current = 0;
    setRetry(0);
    setLoading(true);
    setFailed(false);
  }, [navigationSrc]);

  useLayoutEffect(() => {
    const frame = frameRef.current;
    return () => {
      // An in-app navigation can unmount the iframe before its focusout timeout.
      const doc = frame?.contentDocument;
      if (doc) inlineEditorCleanups.get(doc)?.();
      scrollCleanupRef.current?.();
      scrollCleanupRef.current = null;
    };
  }, []);

  useImperativeHandle(locateBlock, () => (blockId: string) => {
    const doc = frameRef.current?.contentDocument;
    if (!doc?.documentElement.dataset.workbenchPreviewMode) return false;
    const proof = proofUrls.get(doc) ?? new URL(doc.location.href);
    if (proof.searchParams.get("expected_body_hash") !== editorDocumentRef.current?.delivery_guard?.body_hash) return false;
    // A theme may group several paragraphs. Prefer the exact inline field in
    // proof mode; the read-only phone has only the renderer's block anchors.
    const target = doc.querySelector<HTMLElement>(`[data-workbench-inline-block-id="${CSS.escape(blockId)}"]`)
      ?? Array.from(doc.querySelectorAll<HTMLElement>("[data-editor-block-ids]"))
        .find(node => node.dataset.editorBlockIds?.split(",").includes(blockId));
    if (!target) return false;
    target.scrollIntoView({ block: "center" });
    return true;
  }, []);

  useImperativeHandle(capturePosition, () => () => {
    const frame = frameRef.current;
    const doc = frame?.contentDocument;
    if (!frame || !doc?.documentElement) return;
    const { scrollTop, scrollHeight, clientHeight } = doc.documentElement;
    if (!clientHeight) return;
    const atEnd = scrollTop > 0 && scrollTop + clientHeight >= scrollHeight - 2;
    const anchor = atEnd ? null : readingAnchor(doc, "center");
    const version = loadVersionRef.current;
    return () => {
      // Explicit jumps, theme changes and retries own their own scroll position.
      if (frameRef.current !== frame || frame.contentDocument !== doc || loadVersionRef.current !== version) return;
      const html = doc.documentElement;
      restoreFrameScroll(frame, atEnd ? html.scrollHeight : scrollTop,
        anchor && { ...anchor, offset: anchor.offset * html.clientHeight / clientHeight });
    };
  }, []);

  useEffect(() => {
    if (!flushEditsRef) return;
    const flush = async () => {
      const doc = frameRef.current?.contentDocument;
      if (doc) await inlineEditorFlushers.get(doc)?.();
    };
    flushEditsRef.current = flush;
    return () => {
      if (flushEditsRef.current === flush) flushEditsRef.current = null;
    };
  }, [flushEditsRef]);

  useLayoutEffect(() => {
    if (frameRef.current) {
      applyWorkbenchPreviewProfile(
        frameRef.current,
        previewMode,
        editable,
        editorDocumentRef.current,
        callbacksRef.current,
      );
    }
  }, [editable, previewMode, retry]);

  function readFrameScrollTop(frame: HTMLIFrameElement | null = frameRef.current): number {
    if (!frame) return lastScrollTopRef.current;
    try {
      return frame.contentWindow?.scrollY
        ?? frame.contentDocument?.documentElement.scrollTop
        ?? frame.contentDocument?.body.scrollTop
        ?? lastScrollTopRef.current;
    } catch {
      return lastScrollTopRef.current;
    }
  }

  function captureFrameScroll() {
    lastScrollTopRef.current = readFrameScrollTop();
  }

  function bindFrameScrollTracking(frame: HTMLIFrameElement) {
    scrollCleanupRef.current?.();
    const view = frame.contentWindow;
    if (!view) {
      scrollCleanupRef.current = null;
      return;
    }
    const track = () => {
      lastScrollTopRef.current = readFrameScrollTop(frame);
    };
    view.addEventListener("scroll", track, { passive: true });
    track();
    scrollCleanupRef.current = () => view.removeEventListener("scroll", track);
  }

  function restoreFrameScroll(frame: HTMLIFrameElement, scrollTop: number | null, anchor?: ReadingAnchor | null) {
    if (scrollTop === null) return;
    // The article enables smooth anchor scrolling. Restoration is not an
    // anchor click: apply it before revealing this document, without animating.
    try {
      const rect = anchor && frame.contentDocument?.querySelector(anchor.selector)?.getBoundingClientRect();
      const top = anchor && rect?.height
        ? readFrameScrollTop(frame) + rect.top + rect.height * anchor.fraction - anchor.offset
        : scrollTop;
      frame.contentWindow?.scrollTo({ top, behavior: "instant" });
    } catch {
      // Cross-origin previews cannot be restored; current previews are same-origin.
    }
  }

  function retryOrFail(loadVersion: number) {
    if (loadVersion !== loadVersionRef.current) return;
    if (retryRef.current < 1) {
      captureFrameScroll();
      restoreScrollTopRef.current = lastScrollTopRef.current;
      retryRef.current += 1;
      setRetry(retryRef.current);
      setLoading(true);
      return;
    }
    setLoading(false);
    setFailed(true);
  }

  function handleLoad(event: React.SyntheticEvent<HTMLIFrameElement>) {
    const frame = event.currentTarget;
    const scrollTopToRestore = restoreScrollTopRef.current;
    restoreScrollTopRef.current = null;
    applyWorkbenchPreviewProfile(frame, previewMode, editable, editorDocumentRef.current, callbacksRef.current);
    restoreFrameScroll(frame, scrollTopToRestore, readingAnchorRef.current);
    readingAnchorRef.current = null;
    bindFrameScrollTracking(frame);
    const loadVersion = loadVersionRef.current;
    let images: HTMLImageElement[];
    try {
      const doc = frame.contentDocument;
      if (doc && onProofLoaded) {
        const hash = new URL(doc.location.href).searchParams.get("expected_body_hash");
        const conflict = doc.body.hasAttribute("data-delivery-conflict");
        onProofLoaded(conflict ? null : hash, conflict);
      }
      images = Array.from(frame.contentDocument?.images ?? []);
    } catch {
      setLoading(false);
      return;
    }

    if (!images.length) {
      setLoading(false);
      setFailed(false);
      return;
    }

    const verify = () => {
      if (images.some((image) => image.complete && image.naturalWidth === 0)) {
        retryOrFail(loadVersion);
        return;
      }
      if (images.every((image) => image.complete && image.naturalWidth > 0)) {
        setLoading(false);
        setFailed(false);
      }
    };

    verify();
    if (images.every((image) => image.complete)) return;

    const timeout = window.setTimeout(() => retryOrFail(loadVersion), 12000);
    const settle = () => {
      if (!images.every((image) => image.complete)) return;
      window.clearTimeout(timeout);
      verify();
    };
    images.forEach((image) => {
      image.addEventListener("load", settle, { once: true });
      image.addEventListener("error", settle, { once: true });
    });
  }

  return (
    <div className="preview-frame-shell">
      <iframe
        className="preview-frame"
        onLoad={handleLoad}
        ref={frameRef}
        scrolling="yes"
        src={withRetryToken(navigationSrc, retry)}
        title={title}
      />
      {loading ? (
        <div className="preview-frame-state" role="status">
          <span />
          <strong>正在加载新主题预览…</strong>
        </div>
      ) : null}
      {failed ? (
        <div className="preview-frame-state preview-frame-failed" role="alert">
          <strong>部分图片暂时未加载</strong>
          <button
            onClick={() => {
              captureFrameScroll();
              restoreScrollTopRef.current = lastScrollTopRef.current;
              retryRef.current = 0;
              setFailed(false);
              setLoading(true);
              setRetry((value) => value + 1);
            }}
            type="button"
          >
            重新加载预览
          </button>
        </div>
      ) : null}
    </div>
  );
}
