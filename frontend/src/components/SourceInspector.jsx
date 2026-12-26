import { useEffect, useMemo, useState } from "react";

const FIELD_COLORS = {
  organization_name: "#3b82f6",
  tax_id: "#984216",
  document_type: "#6b7280",
  important_dates: "#555e49",
  flag: "#c93b2b",
};

function getHighlightColor(box) {
  if (box.kind === "flag") return FIELD_COLORS.flag;
  return FIELD_COLORS[box.fieldKey] || "#984216";
}

function formatConfPct(conf) {
  if (conf === null || conf === undefined || Number.isNaN(Number(conf))) {
    return "—";
  }
  return `${(Number(conf) * 100).toFixed(1)}%`;
}

function collectFieldBoxes(doc) {
  const ev = doc?.extracted_json?._evidence;
  if (!ev || typeof ev !== "object") return [];

  const boxes = [];
  if (ev.organization_name?.bbox) {
    boxes.push({
      id: "field-organization_name",
      kind: "field",
      fieldKey: "organization_name",
      label: "Organization Name",
      evidence: ev.organization_name,
    });
  }
  if (ev.tax_id?.bbox) {
    boxes.push({
      id: "field-tax_id",
      kind: "field",
      fieldKey: "tax_id",
      label: "Tax / Registry ID",
      evidence: ev.tax_id,
    });
  }
  if (ev.document_type?.bbox) {
    boxes.push({
      id: "field-document_type",
      kind: "field",
      fieldKey: "document_type",
      label: "Document Type",
      evidence: ev.document_type,
    });
  }
  if (ev.important_dates && typeof ev.important_dates === "object") {
    Object.entries(ev.important_dates).forEach(([dateVal, dateEv]) => {
      if (dateEv?.bbox) {
        boxes.push({
          id: `field-date-${dateVal}`,
          kind: "field",
          fieldKey: "important_dates",
          label: `Date (${dateVal})`,
          evidence: dateEv,
        });
      }
    });
  }
  return boxes;
}

export default function SourceInspector({
  apiBase,
  vendorId,
  doc,
  activeHighlight,
  onSelectFieldBox,
}) {
  const ocrStats = doc?.extracted_json?._ocr_stats || null;
  const pages = ocrStats?.pages || [];
  const hasRenderedPages = Boolean(ocrStats?.render_folder && pages.length > 0);

  const [currentPage, setCurrentPage] = useState(1);
  const [showAllBoxes, setShowAllBoxes] = useState(true);
  const [imgError, setImgError] = useState(false);

  useEffect(() => {
    setImgError(false);
    if (activeHighlight?.evidence?.page) {
      setCurrentPage(activeHighlight.evidence.page);
    } else if (pages.length > 0) {
      setCurrentPage(pages[0].page_num);
    } else {
      setCurrentPage(1);
    }
  }, [doc?.id, activeHighlight?.id, activeHighlight?.evidence?.page]);

  const fieldBoxes = useMemo(() => collectFieldBoxes(doc), [doc]);

  const pageMeta =
    pages.find((p) => p.page_num === currentPage) || pages[0] || null;

  const pageWidth =
    pageMeta?.width || activeHighlight?.evidence?.image_width || 1000;
  const pageHeight =
    pageMeta?.height || activeHighlight?.evidence?.image_height || 700;

  const pageFieldBoxes = fieldBoxes.filter(
    (b) => b.evidence?.page === currentPage
  );

  const activeOnPage =
    activeHighlight?.evidence?.page === currentPage ? activeHighlight : null;

  const boxesToRender = useMemo(() => {
    if (!showAllBoxes) return activeOnPage ? [activeOnPage] : [];
    const list = [...pageFieldBoxes];
    if (activeOnPage && !list.some((b) => b.id === activeOnPage.id)) {
      list.push(activeOnPage);
    }
    return list;
  }, [showAllBoxes, pageFieldBoxes, activeOnPage]);

  const pageUrl =
    hasRenderedPages && doc
      ? `${apiBase}/vendors/${vendorId}/documents/${doc.id}/pages/${currentPage}`
      : null;

  if (!doc) {
    return (
      <section className="card inspector-card">
        <div className="card-header-row">
          <h2>Source Inspector</h2>
        </div>
        <p className="subtle-meta">
          Select a document, extracted field, or compliance flag to inspect its highlighted source region.
        </p>
      </section>
    );
  }

  return (
    <section className="card inspector-card" id="source-inspector">
      <div className="card-header-row inspector-header">
        <div>
          <h2>Source Inspector</h2>
          <div className="subtle-meta">
            <span className="doc-type-chip inspector-doc-chip">{doc.doc_type}</span>{" "}
            {doc.filename}
          </div>
        </div>

        {hasRenderedPages && (
          <div className="inspector-controls">
            <label className="inspector-toggle">
              <input
                type="checkbox"
                checked={showAllBoxes}
                onChange={(e) => setShowAllBoxes(e.target.checked)}
              />
              <span>All boxes</span>
            </label>

            {pages.length > 1 && (
              <div className="page-stepper">
                <button
                  type="button"
                  className="btn-view"
                  disabled={currentPage <= 1}
                  onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                >
                  ‹
                </button>
                <span className="subtle-meta">
                  Page {currentPage} / {pages.length}
                </span>
                <button
                  type="button"
                  className="btn-view"
                  disabled={currentPage >= pages.length}
                  onClick={() =>
                    setCurrentPage((p) => Math.min(pages.length, p + 1))
                  }
                >
                  ›
                </button>
              </div>
            )}
          </div>
        )}
      </div>

      {!hasRenderedPages ? (
        <div className="inspector-empty">
          <p className="subtle-meta">
            Page image unavailable — this document was uploaded before Phase 2. Re-upload it to enable bounding-box highlighting and OCR confidence scoring.
          </p>
        </div>
      ) : imgError ? (
        <div className="inspector-empty">
          <p className="error-text">
            Could not load rendered image for page {currentPage} (check that the backend is running and the file exists under <code>uploads/</code>).
          </p>
        </div>
      ) : (
        <>
          <div className="inspector-stage">
            <img
              src={pageUrl}
              alt={`${doc.filename} page ${currentPage}`}
              className="inspector-img"
              onError={() => setImgError(true)}
            />

            <svg
              className="inspector-svg"
              viewBox={`0 0 ${pageWidth} ${pageHeight}`}
              preserveAspectRatio="none"
            >
              {boxesToRender.map((box) => {
                const [x1, y1, x2, y2] = box.evidence.bbox;
                const w = Math.max(1, x2 - x1);
                const h = Math.max(1, y2 - y1);
                const isActive = activeHighlight?.id === box.id;
                const color = getHighlightColor(box);

                return (
                  <rect
                    key={box.id}
                    x={x1}
                    y={y1}
                    width={w}
                    height={h}
                    rx="3"
                    fill={color}
                    fillOpacity={isActive ? 0.24 : 0.08}
                    stroke={color}
                    strokeWidth={isActive ? 3 : 1.5}
                    vectorEffect="non-scaling-stroke"
                    className="inspector-rect"
                    onClick={() =>
                      onSelectFieldBox &&
                      box.kind === "field" &&
                      onSelectFieldBox(doc.id, box)
                    }
                  />
                );
              })}
            </svg>

            {activeOnPage?.evidence?.bbox && (() => {
              const [x1, y1, , y2] = activeOnPage.evidence.bbox;
              const leftPct = Math.min(82, Math.max(0, (x1 / pageWidth) * 100));
              const placeBelow = y1 / pageHeight < 0.1;
              const topPct = placeBelow
                ? (y2 / pageHeight) * 100
                : (y1 / pageHeight) * 100;

              return (
                <div
                  className={`inspector-float-tag ${placeBelow ? "below" : "above"}`}
                  style={{
                    left: `${leftPct}%`,
                    top: `${topPct}%`,
                    background: getHighlightColor(activeOnPage),
                  }}
                >
                  {activeOnPage.label}
                </div>
              );
            })()}
          </div>

          {activeHighlight?.evidence && (
            <div className="inspector-meta-bar">
              <div className="inspector-meta-top">
                <strong>{activeHighlight.label}</strong>
                <div className="inspector-badges">
                  <span className="ocr-badge">
                    {activeHighlight.evidence.source === "pdf_text"
                      ? "Digital PDF · 100%"
                      : `OCR ${formatConfPct(activeHighlight.evidence.ocr_confidence)}`}
                  </span>
                  <span className="subtle-meta">
                    Page {activeHighlight.evidence.page} · Match{" "}
                    {Number(activeHighlight.evidence.match_score).toFixed(0)}%
                  </span>
                </div>
              </div>
              <div className="inspector-matched-text">
                <code>{activeHighlight.evidence.matched_text}</code>
              </div>
            </div>
          )}

          {ocrStats && (
            <div className="inspector-summary-strip">
              <span className="subtle-meta">
                Source:{" "}
                <strong>
                  {ocrStats.ocr_span_count > 0 ? "RapidOCR" : "Native PDF"}
                </strong>
              </span>
              <span className="subtle-meta">
                Avg Conf: <strong>{formatConfPct(ocrStats.avg_confidence)}</strong>
              </span>
              <span className="subtle-meta">
                Min Line: <strong>{formatConfPct(ocrStats.min_confidence)}</strong>
              </span>
              <span className="subtle-meta">
                Grounded Fields: <strong>{fieldBoxes.length}</strong>
              </span>
            </div>
          )}
        </>
      )}
    </section>
  );
}
