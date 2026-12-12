// Only the leading necessity tag is supplied by the brief compiler.
export function imageReason(reason: string): string {
  return reason.replace(/^optional：/, "可选配图：").replace(/^recommended：/, "建议配图：");
}
