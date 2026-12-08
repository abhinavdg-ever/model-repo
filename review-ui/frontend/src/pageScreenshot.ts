import { formatIst } from "./istTime";

/** Full View screenshot (2026-12-08, user): the part of the page on screen, at the image's own
 * resolution, and a downloaded PNG with the chart, page, time and a comment under it. */

const MAX_SIDE = 4000;

/** The visible part of the page image, as the reader sees it (zoom and pan included), or null
 * when the image is not loaded or not on screen. */
export function captureVisiblePage(stage: HTMLElement | null, img: HTMLImageElement | null): HTMLCanvasElement | null {
  if (!stage || !img || !img.complete || !img.naturalWidth) return null;
  const s = stage.getBoundingClientRect();
  const r = img.getBoundingClientRect();
  const left = Math.max(r.left, s.left);
  const top = Math.max(r.top, s.top);
  const right = Math.min(r.right, s.right);
  const bottom = Math.min(r.bottom, s.bottom);
  if (right <= left || bottom <= top || r.width <= 0 || r.height <= 0) return null;
  // Screen box -> the image's own pixels.
  const kx = img.naturalWidth / r.width;
  const ky = img.naturalHeight / r.height;
  const sx = (left - r.left) * kx;
  const sy = (top - r.top) * ky;
  const sw = (right - left) * kx;
  const sh = (bottom - top) * ky;
  const fit = Math.min(1, MAX_SIDE / Math.max(sw, sh));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(sw * fit));
  canvas.height = Math.max(1, Math.round(sh * fit));
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  ctx.fillStyle = "#fff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(img, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
  return canvas;
}

export type ShotInfo = {
  chartName: string;
  pageNumber: number;
  pageCount: number;
  fileName?: string;
  takenAt: Date;
};

function wrap(ctx: CanvasRenderingContext2D, text: string, width: number): string[] {
  const out: string[] = [];
  for (const para of text.split(/\r?\n/)) {
    let line = "";
    for (const word of para.split(/\s+/).filter(Boolean)) {
      const next = line ? `${line} ${word}` : word;
      if (ctx.measureText(next).width <= width || !line) {
        line = next;
      } else {
        out.push(line);
        line = word;
      }
    }
    out.push(line);
  }
  return out;
}

/** The screenshot with a white strip under it: chart · page · file, the time (IST), the comment. */
export function composeShot(shot: HTMLCanvasElement, info: ShotInfo, comment: string): HTMLCanvasElement {
  const width = Math.max(shot.width, 900);
  const font = Math.max(16, Math.round(width / 55));
  const pad = Math.round(font * 0.9);
  const measure = document.createElement("canvas").getContext("2d")!;
  measure.font = `${font}px sans-serif`;
  const heading = [`Chart ${info.chartName}`, `Page ${info.pageNumber} / ${info.pageCount}`, info.fileName]
    .filter(Boolean)
    .join("  ·  ");
  const when = formatIst(info.takenAt.toISOString());
  const body = wrap(measure, comment.trim() || "(no comment)", width - 2 * pad);
  const lineH = Math.round(font * 1.35);
  const footer = pad * 2 + lineH * (2 + body.length) + Math.round(lineH * 0.4);

  const out = document.createElement("canvas");
  out.width = width;
  out.height = shot.height + footer;
  const ctx = out.getContext("2d")!;
  ctx.fillStyle = "#111";
  ctx.fillRect(0, 0, width, shot.height);
  ctx.drawImage(shot, Math.round((width - shot.width) / 2), 0);
  ctx.fillStyle = "#fff";
  ctx.fillRect(0, shot.height, width, footer);
  ctx.fillStyle = "#d0d5dd";
  ctx.fillRect(0, shot.height, width, 2);
  let y = shot.height + pad + font;
  ctx.fillStyle = "#101828";
  ctx.font = `600 ${font}px sans-serif`;
  ctx.fillText(heading, pad, y);
  y += lineH;
  ctx.fillStyle = "#667085";
  ctx.font = `${Math.round(font * 0.85)}px sans-serif`;
  ctx.fillText(when, pad, y);
  y += Math.round(lineH * 1.4);
  ctx.fillStyle = "#101828";
  ctx.font = `${font}px sans-serif`;
  for (const line of body) {
    ctx.fillText(line, pad, y);
    y += lineH;
  }
  return out;
}

/** "<chart>_p<page>_<yyyymmdd-hhmm IST>.png" */
export function shotFileName(info: ShotInfo): string {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    hour12: false,
  }).formatToParts(info.takenAt);
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
  const stamp = `${get("year")}${get("month")}${get("day")}-${get("hour")}${get("minute")}`;
  const chart = info.chartName.replace(/[^\w.-]+/g, "_");
  return `${chart}_p${info.pageNumber}_${stamp}.png`;
}

export function downloadCanvas(canvas: HTMLCanvasElement, name: string, parent: HTMLElement | null): Promise<void> {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (!blob) {
        reject(new Error("Could not make the PNG"));
        return;
      }
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = name;
      // Inside the fullscreen element, so the click lands while fullscreen.
      (parent ?? document.body).appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
      resolve();
    }, "image/png");
  });
}
