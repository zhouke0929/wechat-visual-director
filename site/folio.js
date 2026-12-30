// Each card exhibits one excerpt. The full text lives only in the article reader.
const samples = {
  natural_atlas(article) {
    const heading = article.querySelectorAll('[data-heading-level="2"]')[3];
    const intro = heading?.nextElementSibling;
    const list = intro?.nextElementSibling;
    // Use the article's own emphasis style for the key phrase on this sheet only.
    const line = intro?.firstChild;
    const phrase = "四个页面";
    const start = line?.nodeType === Node.TEXT_NODE ? line.data.indexOf(phrase) : -1;
    const emphasis = article.querySelector('[data-content-role="inline-emphasis"]');
    if (emphasis && start >= 0) {
      const range = document.createRange();
      range.setStart(line, start);
      range.setEnd(line, start + phrase.length);
      range.surroundContents(emphasis.cloneNode(false));
    }
    return [420, heading, intro, list];
  },
  warm_humanist(article) {
    const photo = article.querySelector("#image-slot-001");
    const intro = photo?.nextElementSibling;
    return [385, photo, intro, intro?.nextElementSibling];
  },
  editorial_contrast(article) {
    const quote = article.querySelector("#slot-003");
    quote?.classList.add("sample-quote");
    const table = article.querySelector("table")?.closest("section");
    return [450, quote, quote?.nextElementSibling, table];
  }
};

export function mountSample(card, article) {
  const [width, ...blocks] = samples[card.dataset.editionTheme](article);
  if (blocks.some(block => !block)) throw new Error(`Missing sample block: ${card.id}`);
  const sheet = card.querySelector(".edition-sheet");
  const host = document.createElement("div");
  host.className = "edition-preview";
  const shadow = host.attachShadow({ mode: "open" });
  const style = document.createElement("style");
  style.textContent = `
    *, *::before, *::after { box-sizing: border-box; }
    h3, strong, th, [data-heading-level] { text-wrap: balance; }
    .wechat-document {
      color: #17211f;
      font-family: "Noto Sans SC", "Microsoft YaHei", sans-serif;
      /* Match the 19px body on the 450px proof after each sheet scales to fit. */
      --proof-body: calc(${width}px * 19 / 450);
      width: ${width}px; padding: 0 20px; display: flex; flex-direction: column; gap: 24px;
      position: absolute; left: 50%; top: 50%; transform-origin: 0 0;
      transform: scale(var(--fit, 1)) translate(-50%, -50%);
    }
    .wechat-document > * { margin-block: 0 !important; flex: none; }
    .wechat-document > p,
    [data-theme-grammar="field-log"] > section > p,
    .sample-quote > section > p { font-size: var(--proof-body) !important; line-height: 1.78 !important; }
    .wechat-document > p { text-align: left !important; overflow-wrap: anywhere; }
    .wechat-document > p > [data-content-role="inline-emphasis"] { white-space: nowrap; }
    [data-image-frame="warm_storybook"] + p { letter-spacing: .035em; word-break: keep-all; }
    .sample-quote > section { margin-block: 12px !important; }
    .wechat-document:has(> [data-theme-grammar="notebook-heading"]) { gap: 21px; }
    [data-theme-grammar="notebook-heading"] > strong { font-size: 25px !important; line-height: 1.4 !important; }
    [data-theme-grammar="field-log"] {
      padding: 21px 18px 5px 32px !important;
      background: repeating-linear-gradient(0deg, #f3f6ec, #f3f6ec 31px, #e1eade 32px) !important;
    }
    [data-theme-grammar="field-log"] > section { margin-bottom: 17px !important; }
    [data-theme-grammar="field-log"] > section:last-child { margin-bottom: 10px !important; }
    [data-theme-grammar="field-log"] > section > span { font-size: 13px !important; border-width: 1.5px !important; }
    [data-theme-grammar="field-log"] > section > p {
      width: calc(100% - 12px) !important; padding: 1px 0 12px 17px !important;
      letter-spacing: .035em;
    }
    .wechat-document td { text-wrap: balance; }
    img { display: block; max-width: 100%; height: auto; }
  `;
  const sample = article.cloneNode(false);
  sample.append(...blocks);
  sample.querySelectorAll("img").forEach(img => img.loading = "eager");
  shadow.append(style, sample);
  sheet.replaceChildren(host);

  function fit() {
    const room = sheet.clientHeight - Math.min(52, sheet.clientHeight * .10);
    if (!sheet.clientWidth || !sample.offsetHeight || room <= 0) return;
    host.style.setProperty("--fit", Math.min(sheet.clientWidth / width, room / sample.offsetHeight));
  }
  const watch = new ResizeObserver(fit);
  watch.observe(sheet);
  watch.observe(sample);
  fit();
}
