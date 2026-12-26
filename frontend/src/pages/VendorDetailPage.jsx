import { useCallback, useEffect, useRef, useState } from "react";
import RuleFlag from "../components/Ruleflag";
import SourceInspector from "../components/SourceInspector";

const API_BASE = "http://127.0.0.1:8000/api/v1";

const DOC_TYPE_OPTIONS = [
  { value: "", label: "Auto-detect from document" },
  { value: "PAN", label: "PAN Card" },
  { value: "GST", label: "GST Certificate" },
  { value: "INCORPORATION", label: "Incorporation Certificate" },
  { value: "TRADE_LICENSE", label: "Trade License" },
  { value: "CANCELLED_CHEQUE", label: "Cancelled Cheque" },
  { value: "INVOICE", label: "Invoice" },
  { value: "CONTRACT", label: "Contract" },
  { value: "OTHER", label: "Other" },
];

function formatDateTime(iso) {
  if (!iso) return "—";
  const hasTz = /[zZ]|[+-]\d{2}:\d{2}$/.test(iso);
  const date = new Date(hasTz ? iso : `${iso}Z`);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

function formatLabel(value) {
  return (value || "").replace(/_/g, " ");
}

function getScoreStroke(score, verdict) {
  if (score === null || score === undefined) return "var(--stormy-sky)";
  if (verdict === "APPROVED") return "var(--sage-green)";
  if (verdict === "REVIEW_REQUIRED") return "#c47d38";
  return "var(--burnt-sienna)";
}

function parseEvidence(raw) {
  if (!raw) return null;
  if (typeof raw === "object" && Array.isArray(raw.bbox)) return raw;
  if (typeof raw === "string") {
    try {
      const parsed = JSON.parse(raw);
      return parsed && Array.isArray(parsed.bbox) ? parsed : null;
    } catch {
      return null;
    }
  }
  return null;
}

function formatOcrBadge(ocrStats) {
  if (!ocrStats) return null;
  if (ocrStats.ocr_span_count === 0) {
    return { label: "Digital PDF", tone: "good" };
  }
  const avg = Number(ocrStats.avg_confidence);
  if (Number.isNaN(avg)) return null;
  const pct = (avg * 100).toFixed(1);
  if (avg < 0.65) return { label: `OCR ${pct}%`, tone: "low" };
  if (avg < 0.8) return { label: `OCR ${pct}%`, tone: "mid" };
  return { label: `OCR ${pct}%`, tone: "good" };
}

export default function VendorDetailPage({ vendorId, onBack, onVendorUpdated }) {
  const [vendor, setVendor] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");

  const [selectedFile, setSelectedFile] = useState(null);
  const [docTypeOverride, setDocTypeOverride] = useState("");
  const [dragActive, setDragActive] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState("");
  const [lastUpload, setLastUpload] = useState(null);

  const [evaluating, setEvaluating] = useState(false);
  const [evalError, setEvalError] = useState("");
  const [selectedEvalId, setSelectedEvalId] = useState(null);

  const [inspectorDocId, setInspectorDocId] = useState(null);
  const [activeHighlight, setActiveHighlight] = useState(null);

  const fileInputRef = useRef(null);

  const fetchVendorDetail = useCallback(async () => {
    if (!vendorId) return;
    setLoading(true);
    setLoadError("");
    try {
      const res = await fetch(`${API_BASE}/vendors/${vendorId}`);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || `Failed to load vendor #${vendorId}.`);
      }
      setVendor(data);
    } catch (err) {
      setLoadError(err.message || "Could not load vendor details.");
    } finally {
      setLoading(false);
    }
  }, [vendorId]);

  useEffect(() => {
    setSelectedEvalId(null);
    setLastUpload(null);
    setUploadError("");
    setEvalError("");
    setSelectedFile(null);
    setDocTypeOverride("");
    setInspectorDocId(null);
    setActiveHighlight(null);
    fetchVendorDetail();
  }, [fetchVendorDetail]);

  // Auto-select first document with rendered pages once vendor loads
  useEffect(() => {
    if (!vendor?.documents?.length) return;
    const stillExists = vendor.documents.some((d) => d.id === inspectorDocId);
    if (!stillExists) {
      const withPages = vendor.documents.find(
        (d) => d.extracted_json?._ocr_stats?.render_folder
      );
      setInspectorDocId((withPages || vendor.documents[0]).id);
    }
  }, [vendor, inspectorDocId]);

  const scrollToInspector = () => {
    const el = document.getElementById("source-inspector");
    if (el) el.scrollIntoView({ behavior: "smooth", block: "nearest" });
  };

  const inspectEvidence = (docId, highlight, shouldScroll = true) => {
    setInspectorDocId(docId);
    setActiveHighlight(highlight);
    if (shouldScroll) scrollToInspector();
  };

  const handleFilePick = (file) => {
    if (!file) return;
    setSelectedFile(file);
    setUploadError("");
    setLastUpload(null);
  };

  const handleUpload = async (e) => {
    e.preventDefault();
    if (!selectedFile) {
      setUploadError("Please select a PDF, JPG, JPEG, or PNG file first.");
      return;
    }

    setUploading(true);
    setUploadError("");
    setLastUpload(null);
    try {
      const formData = new FormData();
      formData.append("file", selectedFile);
      if (docTypeOverride) {
        formData.append("doc_type", docTypeOverride);
      }

      const res = await fetch(`${API_BASE}/vendors/${vendorId}/documents`, {
        method: "POST",
        body: formData,
      });

      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || "Document upload failed.");
      }

      setLastUpload(data);
      setInspectorDocId(data.id);
      setActiveHighlight(null);
      setSelectedFile(null);
      setDocTypeOverride("");
      if (fileInputRef.current) fileInputRef.current.value = "";

      await fetchVendorDetail();
      onVendorUpdated();
    } catch (err) {
      setUploadError(err.message || "Upload error.");
    } finally {
      setUploading(false);
    }
  };

  const handleEvaluate = async () => {
    setEvaluating(true);
    setEvalError("");
    try {
      const res = await fetch(`${API_BASE}/vendors/${vendorId}/evaluate`, {
        method: "POST",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || "Evaluation failed.");
      }

      setSelectedEvalId(data.id);
      await fetchVendorDetail();
      onVendorUpdated();
    } catch (err) {
      setEvalError(err.message || "Evaluation error.");
    } finally {
      setEvaluating(false);
    }
  };

  if (loading) {
    return <div className="card empty-state">Loading vendor profile...</div>;
  }

  if (loadError || !vendor) {
    return (
      <div>
        <div className="report-topbar">
          <button type="button" className="btn-link" onClick={onBack}>
            ← Back to Vendors
          </button>
        </div>
        <div className="card empty-state">
          <p className="error-text">{loadError || "Vendor not found."}</p>
        </div>
      </div>
    );
  }

  const latestEval = vendor.evaluations[0] || null;
  const activeEval =
    vendor.evaluations.find((ev) => ev.id === selectedEvalId) || latestEval;
  const isViewingHistorical = Boolean(
    activeEval && latestEval && activeEval.id !== latestEval.id
  );

  const docsById = new Map(vendor.documents.map((d) => [d.id, d]));
  const inspectedDoc = docsById.get(inspectorDocId) || null;
  const crossFlags = (activeEval?.flags || []).filter(
    (f) => f.document_id === null
  );
  const docFlags = (activeEval?.flags || []).filter(
    (f) => f.document_id !== null
  );

  const checklist = vendor.checklist;
  const score = activeEval ? activeEval.score : null;
  const radius = 42;
  const circumference = 2 * Math.PI * radius;
  const dashOffset =
    score === null ? circumference : circumference * (1 - score / 100);

  return (
    <div>
      <div className="report-topbar">
        <button type="button" className="btn-link" onClick={onBack}>
          ← Back to Vendors
        </button>

        <button
          type="button"
          className="btn-primary btn-inline"
          disabled={evaluating || vendor.documents.length === 0}
          onClick={handleEvaluate}
          title={
            vendor.documents.length === 0
              ? "Upload at least one document before evaluating"
              : "Run single-doc + cross-document compliance checks"
          }
        >
          {evaluating
            ? "Evaluating..."
            : latestEval
            ? "Re-run Evaluation"
            : "Run Evaluation"}
        </button>
      </div>

      {evalError && <p className="error-text top-error">{evalError}</p>}

      <section className="card vendor-header-card">
        <div className="result-header">
          <div className="title-row">
            <h1>{vendor.legal_name}</h1>
            <span className="doc-type-chip">{vendor.entity_type}</span>
            <span className={`status-pill status-${vendor.status.toLowerCase()}`}>
              {formatLabel(vendor.status)}
            </span>
          </div>
          <p className="subtitle">
            Vendor #{vendor.id} · Created {formatDateTime(vendor.created_at)} ·
            Updated {formatDateTime(vendor.updated_at)}
          </p>
        </div>

        <div className="score-overview">
          <div className="score-ring-wrapper">
            <svg width="104" height="104" viewBox="0 0 104 104">
              <circle
                cx="52"
                cy="52"
                r={radius}
                fill="none"
                stroke="var(--ivory-sand)"
                strokeWidth="9"
              />
              <circle
                cx="52"
                cy="52"
                r={radius}
                fill="none"
                stroke={getScoreStroke(score, activeEval?.verdict)}
                strokeWidth="9"
                strokeLinecap="round"
                strokeDasharray={circumference}
                strokeDashoffset={dashOffset}
                transform="rotate(-90 52 52)"
                style={{ transition: "stroke-dashoffset 0.45s ease" }}
              />
            </svg>
            <div className="score-ring-text">
              <span>{score !== null ? score : "—"}</span>
              <small>{score !== null ? "/ 100" : "N/A"}</small>
            </div>
          </div>

          <div className="metrics-grid">
            <div className="metric-box">
              <span className="metric-label">
                {isViewingHistorical
                  ? `Verdict (Run #${activeEval.id})`
                  : "Latest Verdict"}
              </span>
              <span className="metric-value">
                {activeEval ? formatLabel(activeEval.verdict) : "Not Evaluated"}
              </span>
            </div>
            <div className="metric-box">
              <span className="metric-label">Documents Uploaded</span>
              <span className="metric-value">{vendor.documents.length}</span>
            </div>
            <div className="metric-box">
              <span className="metric-label">Checklist Complete</span>
              <span className="metric-value">{checklist.completion_pct}%</span>
            </div>
            <div className="metric-box">
              <span className="metric-label">Policy Version</span>
              <span className="metric-value">
                {activeEval?.policy_version || "—"}
              </span>
            </div>
          </div>
        </div>

        {activeEval?.knockout_triggered?.length > 0 && (
          <div className="knockout-banner">
            <strong>Knockout Rule Triggered (Hard Reject):</strong>{" "}
            {activeEval.knockout_triggered.join(", ")}
          </div>
        )}
      </section>

      <div className="vendor-detail-grid">
        {/* Left Column: Checklist + Upload */}
        <div className="vendor-col">
          <section className="card">
            <div className="card-header-row">
              <h2>Document Checklist</h2>
              <span className="subtle-meta">
                {checklist.required.length - checklist.missing.length} /{" "}
                {checklist.required.length} required
              </span>
            </div>

            <div className="checklist-progress">
              <div
                className="checklist-progress-fill"
                style={{ width: `${checklist.completion_pct}%` }}
              />
            </div>

            <div className="checklist-items">
              {checklist.required.map((reqType) => {
                const isReceived = checklist.received.includes(reqType);
                return (
                  <div className="checklist-row" key={reqType}>
                    <span className="checklist-doc-name">
                      {formatLabel(reqType)}
                    </span>
                    <span
                      className={`checklist-badge ${
                        isReceived ? "received" : "missing"
                      }`}
                    >
                      {isReceived ? "✓ Received" : "Missing"}
                    </span>
                  </div>
                );
              })}
            </div>

            {checklist.extra.length > 0 && (
              <div className="checklist-extra">
                <span className="metric-label">Additional Documents</span>
                <div className="extra-chip-row">
                  {checklist.extra.map((extraType) => (
                    <span key={extraType} className="doc-type-chip">
                      {formatLabel(extraType)}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </section>

          <section className="card">
            <div className="card-header-row">
              <h2>Upload Document</h2>
            </div>

            <form onSubmit={handleUpload}>
              <div className="form-field upload-type-field">
                <label className="field-label" htmlFor="vendor-doc-type">
                  Document Type
                </label>
                <select
                  id="vendor-doc-type"
                  className="form-select"
                  value={docTypeOverride}
                  onChange={(e) => setDocTypeOverride(e.target.value)}
                >
                  {DOC_TYPE_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>

              <div
                className={`dropzone compact-dropzone ${
                  dragActive ? "dropzone-active" : ""
                }`}
                onDragOver={(e) => {
                  e.preventDefault();
                  setDragActive(true);
                }}
                onDragLeave={() => setDragActive(false)}
                onDrop={(e) => {
                  e.preventDefault();
                  setDragActive(false);
                  handleFilePick(e.dataTransfer.files?.[0]);
                }}
              >
                <div className="dropzone-icon">📄</div>
                <h3>
                  {selectedFile
                    ? selectedFile.name
                    : "Drop PDF, JPG, or PNG here"}
                </h3>
                <p className="subtitle">Max 10 MB · Magic-byte verified</p>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".pdf,.jpg,.jpeg,.png"
                  style={{ display: "none" }}
                  onChange={(e) => handleFilePick(e.target.files?.[0])}
                />
                <button
                  type="button"
                  className="btn-secondary browse-btn"
                  onClick={() => fileInputRef.current?.click()}
                >
                  {selectedFile ? "Change File" : "Browse Files"}
                </button>
              </div>

              <button
                type="submit"
                className="btn-primary"
                disabled={uploading || !selectedFile}
              >
                {uploading ? "Extracting & Validating..." : "Upload to Vendor"}
              </button>
            </form>

            {uploadError && <p className="error-text">{uploadError}</p>}

            {lastUpload && (
              <div className="inline-notice">
                <div className="notice-header">
                  <strong>Saved as {formatLabel(lastUpload.doc_type)}</strong>
                  <span className="subtle-meta">{lastUpload.filename}</span>
                </div>
                <p className="subtle-meta">
                  Preview checks only — click <strong>Run Evaluation</strong>{" "}
                  above to update the vendor score and cross-document rules.
                </p>
                {lastUpload.preview_flags?.length > 0 ? (
                  <div className="preview-flags-list">
                    {lastUpload.preview_flags.map((flag, idx) => {
                      const ev = parseEvidence(flag.evidence);
                      return (
                        <div key={`${flag.rule_id}-${idx}`} className="flag-with-action">
                          <RuleFlag flag={flag} />
                          {ev && (
                            <button
                              type="button"
                              className="evidence-jump-btn"
                              onClick={() =>
                                inspectEvidence(lastUpload.id, {
                                  id: `preview-${lastUpload.id}-${flag.rule_id}-${idx}`,
                                  kind: "flag",
                                  label: flag.rule_id,
                                  evidence: ev,
                                })
                              }
                            >
                              Show on document (p.{ev.page})
                            </button>
                          )}
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <p className="no-flags">✓ No per-document preview flags.</p>
                )}
              </div>
            )}
          </section>
        </div>

        {/* Right Column: Source Inspector + Flags + Documents + Eval History */}
        <div className="vendor-col">
          <SourceInspector
            apiBase={API_BASE}
            vendorId={vendor.id}
            doc={inspectedDoc}
            activeHighlight={activeHighlight}
            onSelectFieldBox={(docId, box) => inspectEvidence(docId, box, false)}
          />

          <section className="card flags-section">
            <div className="card-header-row">
              <h2>
                Compliance Flags
                {activeEval ? ` (Run #${activeEval.id})` : ""}
              </h2>
              {isViewingHistorical && (
                <button
                  type="button"
                  className="btn-link"
                  onClick={() => setSelectedEvalId(latestEval.id)}
                >
                  Back to Latest
                </button>
              )}
            </div>

            {!activeEval ? (
              <p className="subtle-meta">
                No evaluation run yet. Upload vendor documents and click{" "}
                <strong>Run Evaluation</strong> to inspect cross-document and
                registry rules.
              </p>
            ) : activeEval.flags.length === 0 ? (
              <p className="no-flags">
                ✓ All per-document and cross-document compliance checks passed.
              </p>
            ) : (
              <>
                {crossFlags.length > 0 && (
                  <div className="flags-group">
                    <h3 className="flags-group-title">
                      Cross-Document & Checklist Rules
                    </h3>
                    {crossFlags.map((flag) => (
                      <RuleFlag key={flag.id} flag={flag} />
                    ))}
                  </div>
                )}

                {docFlags.length > 0 && (
                  <div className="flags-group">
                    <h3 className="flags-group-title">Document-Level Rules</h3>
                    {docFlags.map((flag) => {
                      const doc = docsById.get(flag.document_id);
                      const ev = parseEvidence(flag.evidence);
                      return (
                        <div key={flag.id} className="flag-with-doc">
                          <div className="flag-doc-ref-row">
                            <span className="flag-doc-ref">
                              {doc
                                ? `${formatLabel(doc.doc_type)} · ${doc.filename}`
                                : `Document #${flag.document_id}`}
                            </span>
                            {ev && doc && (
                              <button
                                type="button"
                                className="evidence-jump-btn"
                                onClick={() =>
                                  inspectEvidence(doc.id, {
                                    id: `flag-${flag.id}`,
                                    kind: "flag",
                                    label: flag.rule_id,
                                    evidence: ev,
                                  })
                                }
                              >
                                Highlight p.{ev.page}
                              </button>
                            )}
                          </div>
                          <RuleFlag flag={flag} />
                        </div>
                      );
                    })}
                  </div>
                )}
              </>
            )}
          </section>

          <section className="card">
            <div className="card-header-row">
              <h2>Uploaded Documents ({vendor.documents.length})</h2>
            </div>

            {vendor.documents.length === 0 ? (
              <p className="subtle-meta">
                No documents attached to this vendor yet.
              </p>
            ) : (
              <div className="doc-card-list">
                {vendor.documents.map((doc) => {
                  const ext = doc.extracted_json || {};
                  const ev = ext._evidence || {};
                  const ocrBadge = formatOcrBadge(ext._ocr_stats);
                  const isInspected = inspectorDocId === doc.id;

                  const fieldRows = [
                    {
                      key: "organization_name",
                      label: "Organization",
                      value: ext.organization_name || "—",
                      evidence: parseEvidence(ev.organization_name),
                    },
                    {
                      key: "tax_id",
                      label: "Tax / Registry ID",
                      value: ext.tax_id || "—",
                      evidence: parseEvidence(ev.tax_id),
                    },
                    {
                      key: "document_type",
                      label: "Detected Type",
                      value: ext.document_type || "—",
                      evidence: parseEvidence(ev.document_type),
                    },
                    {
                      key: "confidence_score",
                      label: "AI Confidence",
                      value:
                        ext.confidence_score !== undefined
                          ? `${ext.confidence_score}%`
                          : "—",
                      evidence: null,
                    },
                  ];

                  const dateEntries = Object.entries(ev.important_dates || {});

                  return (
                    <div
                      key={doc.id}
                      className={`doc-item-card ${
                        isInspected ? "doc-item-active" : ""
                      }`}
                    >
                      <div className="doc-item-top">
                        <div>
                          <div className="doc-title-line">
                            <span className="doc-type-chip">{doc.doc_type}</span>
                            <span className="filename-cell">{doc.filename}</span>
                            {ocrBadge && (
                              <span
                                className={`ocr-badge ocr-tone-${ocrBadge.tone}`}
                              >
                                {ocrBadge.label}
                              </span>
                            )}
                          </div>
                          <div className="subtle-meta">
                            Doc #{doc.id} · Uploaded{" "}
                            {formatDateTime(doc.created_at)}
                          </div>
                        </div>

                        <button
                          type="button"
                          className={`btn-view ${isInspected ? "btn-view-active" : ""}`}
                          onClick={() => {
                            setInspectorDocId(doc.id);
                            setActiveHighlight(null);
                            scrollToInspector();
                          }}
                        >
                          {isInspected ? "Inspecting" : "Inspect"}
                        </button>
                      </div>

                      <details className="doc-json-toggle" open={isInspected}>
                        <summary>View Extracted Fields</summary>
                        <div className="doc-details-grid">
                          {fieldRows.map((row) => {
                            const highlightId = `field-${row.key}`;
                            const isActive =
                              isInspected && activeHighlight?.id === highlightId;

                            if (!row.evidence) {
                              return (
                                <div key={row.key} className="doc-detail-tile">
                                  <span className="metric-label">
                                    {row.label}
                                  </span>
                                  <span className="doc-detail-val">
                                    {row.value}
                                  </span>
                                </div>
                              );
                            }

                            return (
                              <button
                                key={row.key}
                                type="button"
                                className={`doc-detail-tile doc-detail-clickable ${
                                  isActive ? "active" : ""
                                }`}
                                onClick={() =>
                                  inspectEvidence(doc.id, {
                                    id: highlightId,
                                    kind: "field",
                                    fieldKey: row.key,
                                    label: row.label,
                                    evidence: row.evidence,
                                  })
                                }
                              >
                                <span className="detail-tile-top">
                                  <span className="metric-label">
                                    {row.label}
                                  </span>
                                  <span className="mini-conf">
                                    {row.evidence.source === "pdf_text"
                                      ? "PDF"
                                      : `${(row.evidence.ocr_confidence * 100).toFixed(0)}%`}
                                  </span>
                                </span>
                                <span className="doc-detail-val">
                                  {row.value}
                                </span>
                              </button>
                            );
                          })}
                        </div>

                        {dateEntries.length > 0 && (
                          <div className="doc-date-chips">
                            <span className="metric-label">
                              Important Dates (click to highlight)
                            </span>
                            <div className="extra-chip-row">
                              {dateEntries.map(([dateStr, rawEv]) => {
                                const dEv = parseEvidence(rawEv);
                                if (!dEv) return null;
                                const hId = `field-date-${dateStr}`;
                                const isActive =
                                  isInspected && activeHighlight?.id === hId;
                                return (
                                  <button
                                    key={dateStr}
                                    type="button"
                                    className={`evidence-jump-btn ${
                                      isActive ? "active" : ""
                                    }`}
                                    onClick={() =>
                                      inspectEvidence(doc.id, {
                                        id: hId,
                                        kind: "field",
                                        fieldKey: "important_dates",
                                        label: `Date (${dateStr})`,
                                        evidence: dEv,
                                      })
                                    }
                                  >
                                    {dateStr} · p.{dEv.page}
                                  </button>
                                );
                              })}
                            </div>
                          </div>
                        )}
                      </details>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          {vendor.evaluations.length > 0 && (
            <section className="card">
              <div className="card-header-row">
                <h2>Evaluation History ({vendor.evaluations.length})</h2>
              </div>
              <div className="table-wrapper">
                <table className="history-table">
                  <thead>
                    <tr>
                      <th>Run</th>
                      <th>Score</th>
                      <th>Verdict</th>
                      <th>Flags</th>
                      <th>Policy</th>
                      <th>Timestamp</th>
                    </tr>
                  </thead>
                  <tbody>
                    {vendor.evaluations.map((ev) => {
                      const isActive = activeEval?.id === ev.id;
                      return (
                        <tr
                          key={ev.id}
                          className={`eval-row ${
                            isActive ? "eval-row-active" : ""
                          }`}
                          onClick={() => setSelectedEvalId(ev.id)}
                        >
                          <td>
                            <strong>#{ev.id}</strong>
                            {ev.id === latestEval.id && (
                              <span className="latest-tag">Latest</span>
                            )}
                          </td>
                          <td>{ev.score}/100</td>
                          <td>
                            <span
                              className={`status-pill status-${ev.verdict.toLowerCase()}`}
                            >
                              {formatLabel(ev.verdict)}
                            </span>
                          </td>
                          <td>{ev.flags.length}</td>
                          <td>{ev.policy_version}</td>
                          <td className="timestamp-cell">
                            {formatDateTime(ev.created_at)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </div>
      </div>
    </div>
  );
}
