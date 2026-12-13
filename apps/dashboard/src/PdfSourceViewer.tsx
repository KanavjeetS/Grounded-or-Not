import React, { useEffect, useRef, useState } from 'react';
import { getDocument, GlobalWorkerOptions, type PDFDocumentProxy } from 'pdfjs-dist';
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url';

GlobalWorkerOptions.workerSrc = workerUrl;

export type PdfSourceRegion = {
  bbox: [number, number, number, number];
  coord_origin: 'TOPLEFT' | 'BOTTOMLEFT';
  page_size: [number, number];
  chars: [number, number];
  element: string;
};
export type PdfTarget = { document: string; page: number; sourceRegions?: PdfSourceRegion[]; evidenceText?: string };

function normalizePdfText(text: string): string {
  return text.normalize('NFKC').replace(/-\s*[\r\n]+\s*/g, '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '');
}

export default function PdfSourceViewer({ snapshot, target }: { snapshot: object | null; target: PdfTarget | null }) {
  const [pdf, setPdf] = useState<PDFDocumentProxy | null>(null);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');
  const [textCheck, setTextCheck] = useState<{ matched: boolean | null; extracted: string }>({ matched: null, extracted: '' });
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const readId = useRef(0);
  const currentTask = useRef<ReturnType<typeof getDocument> | null>(null);
  const records = (snapshot as { documents?: unknown } | null)?.documents;
  const matching = Array.isArray(records) ? records.filter(item => item && typeof item === 'object' && item.document_id === target?.document) : [];
  const expected = matching.length === 1 && typeof matching[0].source_sha256 === 'string' && /^[0-9a-f]{64}$/.test(matching[0].source_sha256)
    ? matching[0].source_sha256 as string : null;

  useEffect(() => {
    readId.current += 1;
    setPdf(null); setError(''); setStatus(''); setTextCheck({ matched: null, extracted: '' });
    return () => {
      readId.current += 1;
      const previous = currentTask.current;
      currentTask.current = null;
      if (previous) void previous.destroy();
    };
  }, [snapshot, target?.document]);

  useEffect(() => {
    if (!pdf || !target || !canvasRef.current) return;
    let cancelled = false;
    let render: ReturnType<Awaited<ReturnType<PDFDocumentProxy['getPage']>>['render']> | null = null;
    const canvas = canvasRef.current;
    async function draw() {
      try {
        if (!Number.isInteger(target!.page) || target!.page < 1 || target!.page > pdf!.numPages) throw new Error('The cited page is not present in this PDF.');
        const page = await pdf!.getPage(target!.page);
        if (cancelled) return;
        let extracted = '';
        try {
          const textContent = await page.getTextContent();
          extracted = textContent.items
            .filter((item): item is typeof item & { str: string } => 'str' in item && typeof item.str === 'string')
            .map(item => item.str)
            .join(' ');
        } catch {
          // Keep the visual source available if a PDF has unreadable text or is image-only.
        }
        if (cancelled) return;
        const expectedText = normalizePdfText(target!.evidenceText ?? '');
        const extractedText = normalizePdfText(extracted);
        if (!cancelled) setTextCheck({ matched: expectedText.length >= 12 ? extractedText.includes(expectedText) : null, extracted });
        const viewport = page.getViewport({ scale: 1.25 });
        canvas.width = Math.ceil(viewport.width); canvas.height = Math.ceil(viewport.height);
        const context = canvas.getContext('2d');
        if (!context) throw new Error('The browser could not create the page canvas.');
        render = page.render({ canvas, canvasContext: context, viewport });
        await render.promise;
        if (cancelled) return;
        for (const region of target!.sourceRegions ?? []) {
          const [left, top, right, bottom] = region.bbox;
          const pdfTop = region.coord_origin === 'TOPLEFT' ? region.page_size[1] - top : top;
          const pdfBottom = region.coord_origin === 'TOPLEFT' ? region.page_size[1] - bottom : bottom;
          const [x1, y1] = viewport.convertToViewportPoint(left, pdfBottom);
          const [x2, y2] = viewport.convertToViewportPoint(right, pdfTop);
          const x = Math.min(x1, x2); const y = Math.min(y1, y2);
          const width = Math.abs(x2 - x1); const height = Math.abs(y2 - y1);
          context.fillStyle = 'rgba(255, 196, 61, 0.28)';
          context.strokeStyle = '#bd7910'; context.lineWidth = 2;
          context.fillRect(x, y, width, height); context.strokeRect(x, y, width, height);
        }
      } catch (cause) {
        if (!cancelled) setError(cause instanceof Error ? cause.message : 'Unable to render the PDF page.');
      }
    }
    setError('');
    void draw();
    return () => { cancelled = true; render?.cancel(); };
  }, [pdf, target?.page, target?.sourceRegions, target?.evidenceText]);

  async function openFile(file: File | undefined) {
    const id = ++readId.current;
    setPdf(null); setError(''); setStatus(''); setTextCheck({ matched: null, extracted: '' });
    const previous = currentTask.current;
    currentTask.current = null;
    if (previous) await previous.destroy();
    if (id !== readId.current) return;
    if (!file || !expected) return;
    try {
      setStatus('Checking file hash…');
      const bytes = await file.arrayBuffer();
      const digest = await crypto.subtle.digest('SHA-256', bytes);
      const actual = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
      if (id !== readId.current) return;
      if (actual !== expected) throw new Error('This PDF does not match the source hash in the snapshot.');
      const task = getDocument({ data: new Uint8Array(bytes) });
      currentTask.current = task;
      const loaded = await task.promise;
      if (id !== readId.current) { await task.destroy(); return; }
      setPdf(loaded); setStatus('Source file hash matches the snapshot.');
    } catch (cause) {
      if (id === readId.current) { setStatus(''); setError(cause instanceof Error ? cause.message : 'Unable to open the PDF.'); }
    }
  }

  if (!target) return null;
  return <section className="pdf-viewer" aria-label="PDF source page">
    <h3>Source PDF · page {target.page}</h3><p className="sub">{target.document}</p>
    <p className="sub">Select the original PDF. It stays in this browser; the hash checks that it matches this draft snapshot. Highlighted boxes show Docling source regions mapped to this evidence.</p>
    {expected ? <><label htmlFor="source-pdf">ORIGINAL SOURCE PDF</label><input id="source-pdf" type="file" accept=".pdf,application/pdf" onChange={event => { const file = event.target.files?.[0]; event.target.value = ''; void openFile(file); }} />
      <p className="sub" aria-live="polite">{status}</p>{pdf && <>
        {textCheck.matched === true && <p className="sub" role="status">PDF.js page text contains the cited excerpt after Unicode and punctuation normalization. This is a review aid, not a verifier decision.</p>}
        {textCheck.matched === false && <p className="error" role="status">PDF.js page text does not exactly contain the cited excerpt. Check the page and extracted text manually; OCR and layout differences can cause a mismatch.</p>}
        {textCheck.matched === null && <p className="sub" role="status">The cited excerpt is too short for automatic text comparison; verify the page visually.</p>}
        <canvas key={target.page} ref={canvasRef} className="pdf-page" aria-label={`Page ${target.page} of ${target.document}`} />
        {textCheck.extracted && <details className="pdf-extracted-text"><summary>Review PDF.js extracted page text</summary><pre>{textCheck.extracted.length > 12000 ? `${textCheck.extracted.slice(0, 12000)}\n… extracted text truncated …` : textCheck.extracted}</pre></details>}
      </>}</>
      : <p className="error">The snapshot does not contain an unambiguous PDF source hash for this document.</p>}
    {error && <p className="error" role="alert">{error}</p>}
  </section>;
}
