import type { ContentEditorDocument, DeliveryGuard, PublicationMetadata, VisualPlan } from "./types";

export function sameDraft(a: PublicationMetadata, b: PublicationMetadata) {
  return a.author === b.author && a.digest === b.digest
    && a.content_source_url === b.content_source_url && a.show_cover_pic === b.show_cover_pic;
}

// A → B → A is not clean while B is in flight or its acknowledgement was lost.
export function metadataPending(confirmed: PublicationMetadata, latest: PublicationMetadata,
  uncertain: PublicationMetadata | null, saving = false) {
  return saving || uncertain !== null || !sameDraft(confirmed, latest);
}

type PlanScope = Pick<DeliveryGuard, "task_id" | "plan_id">;

export function belongsToPlan(taskId: string, planId: string | null | undefined, ...parts: PlanScope[]) {
  return !!planId && parts.every(part => part.task_id === taskId && part.plan_id === planId);
}

// Content autosave acknowledges the body, never a cover changed in another tab.
// When returning to the tab, the separately fetched task must describe this same body.
export function reviewedBodyGuard(
  taskId: string, plan: Pick<VisualPlan, "id" | "revision"> | null | undefined,
  editor: ContentEditorDocument | null, expected?: DeliveryGuard,
): DeliveryGuard | null {
  const guard = editor?.delivery_guard;
  if (!editor || !guard || !plan || !belongsToPlan(taskId, plan.id, editor, guard)
    || guard.plan_revision !== plan.revision || guard.content_revision !== editor.revision) return null;
  if (expected && (!belongsToPlan(taskId, plan.id, expected) || expected.plan_revision !== plan.revision
    || expected.content_revision !== editor.revision || expected.body_hash !== guard.body_hash)) return null;
  return guard;
}
