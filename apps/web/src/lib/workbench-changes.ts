import {
  getContentEditor, getCoverWorkspace, getDraftOperations, getImageSlots, getPlans,
  getPublicationReadiness, getPublicationRevisions, getTask,
} from "./api";
import { belongsToPlan, reviewedBodyGuard, sameDraft } from "./edit-guards";
import type {
  ContentEditorDocument, CoverWorkspace, ImageSlotList, PublicationMetadata, TaskDetail,
} from "./types";

type Reviewed = {
  detail: TaskDetail;
  editor: ContentEditorDocument;
  images: ImageSlotList | null;
  cover: CoverWorkspace | null;
  metadata: PublicationMetadata;
};

// A task version alone misses independent edits and unselected image candidates.
// Stage all reads before the caller decides whether the local desk is safe to change.
export async function readWorkbenchChanges(before: Reviewed) {
  const { id } = before.detail.task;
  const detail = await getTask(id);
  const plan = detail.task.selected_plan_id;
  if (!plan || detail.task.id !== id || !detail.review_path || !detail.delivery_guard
    || !belongsToPlan(id, plan, detail.delivery_guard)) return null;

  const [images, cover] = await Promise.all([getImageSlots(id, plan), getCoverWorkspace(id, plan)]);
  if (!belongsToPlan(id, plan, images, cover)) return null;
  const bodyChanged = detail.delivery_guard.body_hash !== before.editor.delivery_guard.body_hash;
  const metadata = detail.task.publication_draft_metadata;
  const publicationChanged = detail.task.version !== before.detail.task.version
    || detail.task.active_publication_revision_id !== before.detail.task.active_publication_revision_id
    || detail.task.status !== before.detail.task.status;
  const metadataChanged = !sameDraft(metadata, before.metadata);
  // The hidden desks can still carry the previous content revision and title
  // after *our own* save. Compare asset writes, not derived briefs or prompts.
  // After an initial failure, the first successful read is the baseline.
  const oldSlots = before.images?.items ?? images.items;
  const oldCovers = before.cover?.candidates ?? cover.candidates;
  const imagesChanged = images.items.length !== oldSlots.length || images.items.some((item, i) => {
    const previous = oldSlots[i];
    return item.image_slot_id !== previous.image_slot_id
      || item.state.image_revision !== previous.state.image_revision;
  });
  const coverChanged = detail.delivery_guard.cover_hash !== before.detail.delivery_guard?.cover_hash
    || cover.candidates.length !== oldCovers.length
    || cover.candidates.some((candidate, i) => {
      const previous = oldCovers[i];
      return candidate.id !== previous.id || candidate.machine_checks.crop_revision !== previous.machine_checks.crop_revision;
    });
  if (!bodyChanged && !publicationChanged && !metadataChanged && !imagesChanged && !coverChanged) {
    // A missing baseline is not an empty gallery. Recover silently, including
    // when the first successful response really does contain zero candidates.
    if (!before.images || !before.cover) return { recoveryOnly: true as const, images, cover };
    return null;
  }

  const existing = new Set(oldSlots.flatMap(item => item.state.candidates.map(c => c.id)));
  const newImage = images.items.flatMap(item => item.state.candidates).find(c => !existing.has(c.id));
  const newCover = cover.candidates.find(c => !oldCovers.some(old => old.id === c.id));
  const [proof, publication, readiness] = await Promise.all([
    bodyChanged ? Promise.all([getPlans(id), getContentEditor(id)]) : null,
    detail.task.active_publication_revision_id
      ? Promise.all([getPublicationRevisions(id), getDraftOperations(id)]) : null,
    getPublicationReadiness(id),
  ]);
  // Never combine a preview, plan or frozen version from different writes.
  if (proof) {
    const [plans, editor] = proof;
    if (plans.task_id !== id || plans.selected_plan_id !== plan
      || !reviewedBodyGuard(id, plans.plans.find(p => p.id === plan), editor, detail.delivery_guard)) return null;
  }
  if (publication && detail.task.active_publication_revision_id
    && !publication[0].some(r => r.id === detail.task.active_publication_revision_id)) return null;
  return { recoveryOnly: false as const, detail, images, cover, proof, publication, readiness, imageId: newImage?.id, coverId: newCover?.id };
}
