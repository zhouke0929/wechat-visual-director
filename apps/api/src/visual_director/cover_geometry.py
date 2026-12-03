"""The editable master, default headline window and its smaller compositional safe area."""

WECHAT_COVER_MASTER_SIZE = (1080, 864)
WECHAT_HEADLINE_COVER_SIZE = (900, 383)
COVER_MASTER_RATIO = "5:4"
HEADLINE_RATIO = f"{WECHAT_HEADLINE_COVER_SIZE[0] / WECHAT_HEADLINE_COVER_SIZE[1]:.2f}:1"
MASTER_SIZE_LABEL = "%dx%d" % WECHAT_COVER_MASTER_SIZE
HEADLINE_SIZE_LABEL = "%dx%d" % WECHAT_HEADLINE_COVER_SIZE
COVER_FIT_LABEL = f"{MASTER_SIZE_LABEL}_contain_over_soft_backdrop"

# At default zoom, 1080 * 383 / 900 = 460 of the master's 864 rows survive.
# Compose a little inside that window; the rest is scenery, not letterboxing.
SAFE_HEIGHT_PERCENT = 45
COVER_FRAMING_EN = (
    f"One focus. For the {HEADLINE_RATIO} crop, keep key action and related objects large in the "
    f"middle {SAFE_HEIGHT_PERCENT} percent of canvas height, clear of both sides. Extend scenery above and below; no drawn frame."
)
COVER_FRAMING_ZH = (
    f"按居中{HEADLINE_RATIO}横封取景，关键动作和相关物件保持醒目，集中在画面高度中央{SAFE_HEIGHT_PERCENT}%的横带，"
    "左右留余量。上下自然延展环境，不画边框，不为塞进全身而缩小主体。"
)
