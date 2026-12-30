# Static product showcase

This directory is the public, backend-free GitHub Pages surface for WeChat Visual Director.

- `index.html`, `styles.css`, `editorial.css`, `app.js`: product landing page and interactive theme browser; `editorial.css` is the full-site editorial design layer;
- `folio.js`: three paper excerpts built from copies of the public articles. It fits the excerpts to the available paper without changing the full reader;
- `brand.css`: shared colors, typography and page gutters for the homepage and article pages;
- `data/theme-index.json` and `data/previews/<id>.json`: lightweight covers and individual article previews;
- `data/themes.json`: the full renderer snapshot used by export checks and workbench fixtures, not fetched by the homepage. `python scripts/export_theme_gallery.py` produces all three from the same catalog;
- `articles/`: curated static 405px article previews with local image assets;
- `assets/generated/`: compressed showcase images approved for public display.

## Brand and promotional media

The public brand uses ivory `#FFF8F4`, plum `#30223B` and coral `#F26078`,
with `#B83450` for small accent text. The approved comma mascot is used in
the navigation, footer and favicon. Full article contents and theme-catalog
HTML retain their own typography and palettes.

The hero pairs a café photograph with paper excerpts. Visitors can copy the
Agent installation instructions, open GitHub or select “排版演示” to watch
the 48-second film in a dialog with native playback, volume and fullscreen
controls. The MP4 does not autoplay or download on page load (`preload="none"`).
Without JavaScript, the link opens the MP4 directly. “看排版” in the navigation
leads to the three finished articles.

Run `python scripts/sync_public_brand_assets.py` after updating the approved
repository mascot, video or poster. It mirrors those exact files into the
self-contained `site/assets/` deployment and records hashes in
`assets/media/sources.json`; it does not publish anything. Video music has its
own third-party license and is not licensed as project source code.

## A gallery, not a long-form manual

The homepage has four chapters: the introduction, finished articles, theme
library and custom theme creation. In the desktop stack, one wheel gesture
adds or removes a pair of hero excerpts, turns a chapter or switches one
featured theme. Articles scroll independently inside the reader and previews.
Narrow or short viewports use normal document flow.

On wide screens, `#cases` shows three papers side by side on a walnut desk
(`assets/generated/desk-walnut.webp`). They show a checklist, an illustrated
passage, and a quotation with a table. Each excerpt uses blocks from its
published article, sized to fit the sheet. Select a paper to read the full
article, then close the reader or try its theme. The article links also work
without JavaScript. The three complete articles share `articles/article.css`:
a 405px viewport with 24px inner gutters, matching the workbench's mobile
source width (not its 600px proofreading content width). Smaller screens fit
their available width; larger screens do not stretch the article. Keep source
width and article labels in sync with `ArticlePreviewViewport`.

The theme library shows six representative covers in a stack. On wide
screens, page scroll and the previous and next buttons draw each cover from
behind the stack and lay it on top. Each selection restyles the same article
and updates the description and solid circle behind the phone. The paper
texture stays on the page background. The catalog selector exposes every
built-in theme. Narrow screens use a horizontal specimen strip and short
phones use the catalog selector.
Use `?theme=<id>#themes` to load that sample instead of the default. The browser
reuses loaded articles. A failed switch keeps the current article and scroll
position and offers a retry; a late response never replaces a newer selection.
Preserve the established
`#cases`, `#themes`, `#image-system`, `#workflow` and `#faq` link targets.
The workbench theme album includes 14 foundation specimens and 12 semantic
components. The public theme phone shows a sample article.
The phone shrinks to fit on narrow screens. Check that the final article block
is reachable and that selecting a new theme resets the scroll position
without moving the frame.

At `#custom-themes`, the desktop layout pairs three reference images with
the Spring Fold Notes edition of the coffee-corner article on a plum cutting
mat. The full article and illustrations come from the static export.
The theme and installation prompts are available below the comparison.
Installation copy feedback uses a fixed-position toast and a fixed-size button;
if both clipboard paths fail, show a selectable prompt in an accessible dialog.
The manual dialog must show the prompt associated with the clicked button,
whether installation or custom-theme creation.

Browser regression (public fixtures only; build `apps/web` first for the
workbench gallery). From the repository root:

```bash
python -m pip install -e "apps/api[dev,browser]"
python -m playwright install chromium
python scripts/check-product-showcase-ui.py --channel chromium --artifacts .tmp/showcase
python scripts/test_theme_gallery_browser.py --with-unavailable-fixture
```

The first script routes public assets from this checkout inside the test browser,
so no server is required. Pass `--url http://127.0.0.1:<port>/` to test a running
preview or the deployed site. It checks all themes at six viewport sizes,
desktop card navigation, featured choices where visible, the complete theme
selector, phone scroll boundaries, article dialogs, manual-copy fallback,
catalog retry and no-JS article links. The second script serves the gallery
from an isolated local fixture and checks recovery when a sample is unavailable.
Use `--refresh-theme-image` after a theme-gallery change to
refresh only the README gallery screenshot. `--refresh-promotional-assets` refreshes the hero,
article excerpts and theme screenshots used in README/social sharing; do not
overwrite approved art. README keeps three visual groups: finished editions,
theme switching and the real editing workbench. Avoid repeating the same image
examples in another large feature panel. Promotional screenshots render at 2x
device pixel density for clarity on large and high-density screens.
The README article screenshot captures `.layout-demo` directly. When updating
the public articles, check that each sheet still shows its intended excerpt
in full before refreshing the screenshot.

Product-facing prose describes capabilities and user outcomes. Do not import
internal iteration history or compare the product against its own old interface
(for example, a removed editing popup or Markdown-upload entry). Keep necessary
installation, cost and permission boundaries, expressed as current behavior.

`python scripts/capture_readme_workbench.py` refreshes `article-review.png` and
`article-mobile-review.png` from the real built workbench. README shows two full
screenshots vertically: the theme picker with the editable proof first, then
image review with a read-only phone preview of the same article. Pass
`--workbench-only` to keep the website screenshots unchanged. In both views,
do not crop out the phone or combine the views into a promotional board.
It uses only the public campus sample and curated local
images, a fresh test database and a loopback service that stops after capture.
It never uses saved credentials, existing tasks or model/publishing requests.
API dependencies, Playwright and Edge must be available in the chosen Python.

## Search and AI-retrieval maintenance

Keep the product entity consistent across the repository README, the visible
homepage, title/description/social metadata, SoftwareApplication JSON-LD and
`llms.txt`: WeChat Visual Director / 公众号视觉主编 / 微信公众号 AI 排版 Skill.
Use natural descriptions of Markdown-to-WeChat rendering, in-place editing,
themes, image generation and draft delivery; do not replace the product name
with slogans or add keyword stuffing, hidden search text or invented reviews.

Important facts and FAQs must be visible in the static HTML, not only in images,
JavaScript or structured data. Keep structured data consistent with visible copy.
`llms.txt` is an optional concise source map for readers and agents, not an
indexing requirement or a promise of AI citations. Google's guidance states that
AI search uses the same SEO fundamentals and needs no special AI markup:
https://developers.google.com/search/docs/appearance/ai-features

The canonical page URL is the published GitHub Pages URL. Keep `sitemap.xml`
limited to real public pages; change `lastmod` only when that page materially
changes, not on every package release. A robots.txt policy must be served at the
origin root to control crawlers; this project site's nested robots.txt is not a
substitute for control of the account-level root. Do not block the product pages.

Default install prompts link to `main/INSTALL_FOR_AGENT.md`, and manual commands
use current `main/scripts/install-release.*` entry points. Installers resolve
`main/VERSION` and require matching published assets. Never pin a historical version
in current entry points or assume `/releases/latest` includes prereleases.
Historical release notes can retain their own version-specific commands.

Run the documentation regressions before publishing:

```bash
python -m pytest apps/api/tests/test_public_docs.py -q
```

After deployment, check live HTTP status, canonical URLs and the installed-version
receipt. Search Console indexing and actual search / AI referral data require the
site owner's access; local tests cannot prove rankings, indexing or citations.

The site must not contain task databases, local settings, API keys, AppSecrets, access tokens, runtime logs, or unpublished company material. It intentionally cannot create tasks, generate images, or publish to WeChat.

Windows is the canonical renderer for the public snapshot. The consistency
check compares layout and decoded decoration pixels, not PNG compression.
Before committing a theme change, run on Windows:

```bash
python scripts/export_theme_gallery.py
python scripts/export_theme_gallery.py --check
```
