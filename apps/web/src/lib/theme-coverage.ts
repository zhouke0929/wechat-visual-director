import type { ThemeGalleryItem } from "./types";

const roleLabels: Record<string, string> = {
  hero: "文章标题", heading: "章节标题", subheading: "小标题", lead: "导语", quote: "引用",
  list: "普通列表", question_hook: "问题引入", numbered_insight: "编号要点",
  evidence_callout: "证据说明", before_after_timeline: "前后变化", logic_path: "逻辑路径",
  concept_explainer: "概念解释", case_card: "案例", warning_note: "提醒",
  action_checklist: "行动清单", faq_card: "问答", comparison_card: "对比",
  section_summary: "章节小结", divider: "分隔线", image_caption: "图片说明", closing_cta: "收尾",
};

export const themeRoleLabel = (role: string) => roleLabels[role] || role;
function themeCoverageLabel(report: ThemeGalleryItem["delivery_report"]): string {
  const coverage = report?.coverage;
  if (!coverage) return "";
  if (coverage.status === "inherited") return "沿用基础主题布局";
  const same = report?.design_review?.unchanged_template_roles.length ?? 0;
  if (same === coverage.total_count) return "全部布局与示例相同";
  const inherited = coverage.missing_roles.length;
  const notes = [];
  if (same) notes.push(`${same} 项布局与示例相同`);
  if (inherited) notes.push(`${inherited} 项沿用基础布局`);
  return notes.join(" · ");
}

// Installation, similarity to a template and the saved WeChat fixture are independent.
export function themeReview(report: ThemeGalleryItem["delivery_report"], evidence?: ThemeGalleryItem["wechat_acceptance"]) {
  const blocked = report?.rehearsal.status === "blocking" || report?.local_delivery === "blocking";
  const verified = !blocked && evidence?.status === "owner_reported_pass"
    && evidence.scope === "acceptance_fixture_saved_roundtrip"
    && evidence.paths.includes("clipboard") && evidence.paths.includes("api_draft");
  const layout = themeCoverageLabel(report);
  const needsReview = layout || report?.design_review?.status === "not_checked";
  const status = blocked ? "交付检查发现问题" : verified ? "该版样稿已通过微信实测"
    : needsReview ? "本机可用 · 建议看样张" : "本机可用";
  return { status, blocked, verified, layout };
}
