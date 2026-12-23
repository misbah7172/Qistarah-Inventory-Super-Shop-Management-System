export interface PrintSheetOptions {
  title?: string;
  pageSizeCss?: string;
  pageMarginMm?: number;
}

export function printElementInIframe(
  sourceEl: HTMLElement | null,
  options: PrintSheetOptions = {}
): void {
  if (!sourceEl) return;

  const {
    title = "Print Labels",
    pageSizeCss = "auto",
    pageMarginMm = 5,
  } = options;

  const iframe = document.createElement("iframe");
  iframe.setAttribute("aria-hidden", "true");
  iframe.style.position = "fixed";
  iframe.style.right = "0";
  iframe.style.bottom = "0";
  iframe.style.width = "800px";
  iframe.style.height = "600px";
  iframe.style.opacity = "0";
  iframe.style.pointerEvents = "none";
  iframe.style.border = "0";
  document.body.appendChild(iframe);

  const doc = iframe.contentDocument;
  const win = iframe.contentWindow;
  if (!doc || !win) {
    iframe.remove();
    return;
  }

  const styleNodes = Array.from(
    document.querySelectorAll('link[rel="stylesheet"], style')
  )
    .map((node) => node.outerHTML)
    .join("\n");

  const html = `<!doctype html>
<html>
  <head>
    <meta charset="utf-8" />
    <title>${title.replace(/[<>&"]/g, "")}</title>
    ${styleNodes}
    <style>
      @page {
        size: ${pageSizeCss};
        margin: ${pageMarginMm}mm;
      }
      html, body {
        margin: 0 !important;
        padding: 0 !important;
        background: #ffffff !important;
        color: #000000 !important;
        height: auto !important;
        overflow: visible !important;
        -webkit-print-color-adjust: exact;
        print-color-adjust: exact;
      }
      .print-sheet {
        display: flex;
        flex-wrap: wrap;
        align-items: flex-start;
        align-content: flex-start;
        gap: ${pageMarginMm === 0 ? "0" : "4mm"};
        width: 100%;
      }
    </style>
  </head>
  <body>
    <div class="print-sheet">${sourceEl.innerHTML}</div>
  </body>
</html>`;

  doc.open();
  doc.write(html);
  doc.close();

  const cleanup = () => {
    setTimeout(() => {
      if (iframe.parentNode) {
        iframe.parentNode.removeChild(iframe);
      }
    }, 300);
  };

  let printed = false;
  const triggerPrint = () => {
    if (printed) return;
    printed = true;
    win.addEventListener("afterprint", cleanup, { once: true });
    win.requestAnimationFrame(() => {
      win.requestAnimationFrame(() => {
        win.focus();
        win.print();
        setTimeout(cleanup, 60_000);
      });
    });
  };

  const links = Array.from(doc.querySelectorAll('link[rel="stylesheet"]'));
  const pendingImages = Array.from(doc.querySelectorAll("img")).filter(
    (img) => !img.complete
  );
  const totalWait = links.length + pendingImages.length;
  if (totalWait === 0) {
    triggerPrint();
    return;
  }

  let remaining = totalWait;
  const onAssetDone = () => {
    remaining -= 1;
    if (remaining <= 0) {
      triggerPrint();
    }
  };
  for (const link of links) {
    link.addEventListener("load", onAssetDone, { once: true });
    link.addEventListener("error", onAssetDone, { once: true });
  }
  for (const img of pendingImages) {
    img.addEventListener("load", onAssetDone, { once: true });
    img.addEventListener("error", onAssetDone, { once: true });
  }
  setTimeout(triggerPrint, 600);
}
