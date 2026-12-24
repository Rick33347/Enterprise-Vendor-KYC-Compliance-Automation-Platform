import { useMemo, useState } from "react";

const API_BASE = "http://127.0.0.1:8000/api/v1";

const ENTITY_OPTIONS = [
  { value: "COMPANY", label: "Company (Pvt Ltd / Ltd)" },
  { value: "FIRM_LLP", label: "Firm / LLP" },
  { value: "INDIVIDUAL", label: "Individual / Proprietorship" },
];

const STATUS_FILTERS = ["ALL", "DRAFT", "IN_REVIEW", "APPROVED", "REJECTED"];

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

function formatStatusLabel(status) {
  return (status || "DRAFT").replace(/_/g, " ");
}

export default function VendorsPage({
  vendors,
  loading,
  onSelectVendor,
  onVendorsChanged,
}) {
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [legalName, setLegalName] = useState("");
  const [entityType, setEntityType] = useState("COMPANY");
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState("");

  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("ALL");

  const stats = useMemo(() => {
    return {
      total: vendors.length,
      approved: vendors.filter((v) => v.status === "APPROVED").length,
      inReview: vendors.filter((v) => v.status === "IN_REVIEW").length,
      rejected: vendors.filter((v) => v.status === "REJECTED").length,
    };
  }, [vendors]);

  const filteredVendors = useMemo(() => {
    const query = search.trim().toLowerCase();
    return vendors.filter((v) => {
      const matchesStatus = statusFilter === "ALL" || v.status === statusFilter;
      const matchesQuery =
        !query ||
        v.legal_name.toLowerCase().includes(query) ||
        v.entity_type.toLowerCase().includes(query) ||
        String(v.id).includes(query);
      return matchesStatus && matchesQuery;
    });
  }, [vendors, search, statusFilter]);

  const handleCreateVendor = async (e) => {
    e.preventDefault();
    const trimmed = legalName.trim();
    if (trimmed.length < 2) {
      setCreateError("Legal name must be at least 2 characters.");
      return;
    }

    setCreating(true);
    setCreateError("");
    try {
      const res = await fetch(`${API_BASE}/vendors`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          legal_name: trimmed,
          entity_type: entityType,
        }),
      });

      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || "Failed to create vendor.");
      }

      setLegalName("");
      setEntityType("COMPANY");
      setShowCreateForm(false);
      await onVendorsChanged();
      onSelectVendor(data.id);
    } catch (err) {
      setCreateError(err.message || "Could not reach backend API.");
    } finally {
      setCreating(false);
    }
  };

  return (
    <div>
      <header className="page-header">
        <div>
          <span className="badge-tag">Phase 1 · Multi-Doc KYB</span>
          <h1>Vendors</h1>
          <p className="subtitle">
            Manage vendor dossiers, track required documents, and run cross-document compliance evaluations.
          </p>
        </div>

        <button
          type="button"
          className="btn-primary btn-inline"
          onClick={() => {
            setShowCreateForm((prev) => !prev);
            setCreateError("");
          }}
        >
          {showCreateForm ? "Close Form" : "+ New Vendor"}
        </button>
      </header>

      <section className="kpi-grid">
        <div className="kpi-card">
          <span className="kpi-label">Total Vendors</span>
          <span className="kpi-value">{stats.total}</span>
        </div>
        <div className="kpi-card kpi-approved">
          <span className="kpi-label">Approved</span>
          <span className="kpi-value">{stats.approved}</span>
        </div>
        <div className="kpi-card kpi-review">
          <span className="kpi-label">In Review</span>
          <span className="kpi-value">{stats.inReview}</span>
        </div>
        <div className="kpi-card kpi-rejected">
          <span className="kpi-label">Rejected</span>
          <span className="kpi-value">{stats.rejected}</span>
        </div>
      </section>

      {showCreateForm && (
        <section className="card vendor-create-card">
          <div className="card-header-row">
            <h2>Register New Vendor</h2>
          </div>
          <form className="vendor-form-grid" onSubmit={handleCreateVendor}>
            <div className="form-field">
              <label className="field-label" htmlFor="vendor-legal-name">
                Legal Name
              </label>
              <input
                id="vendor-legal-name"
                type="text"
                className="form-input"
                placeholder="e.g., Bharat Precision Components Pvt Ltd"
                value={legalName}
                onChange={(e) => setLegalName(e.target.value)}
                required
              />
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="vendor-entity-type">
                Entity Type
              </label>
              <select
                id="vendor-entity-type"
                className="form-select"
                value={entityType}
                onChange={(e) => setEntityType(e.target.value)}
              >
                {ENTITY_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="form-actions">
              <button
                type="submit"
                className="btn-primary btn-inline"
                disabled={creating}
              >
                {creating ? "Creating..." : "Create & Open"}
              </button>
            </div>
          </form>
          {createError && <p className="error-text">{createError}</p>}
        </section>
      )}

      <section className="card">
        <div className="filter-bar">
          <input
            type="text"
            className="search-input"
            placeholder="Search by vendor name, entity type, or ID..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <div className="filter-pills">
            {STATUS_FILTERS.map((status) => (
              <button
                key={status}
                type="button"
                className={`filter-pill ${statusFilter === status ? "active" : ""}`}
                onClick={() => setStatusFilter(status)}
              >
                {formatStatusLabel(status)}
              </button>
            ))}
          </div>
        </div>

        {loading ? (
          <div className="empty-state">Loading vendors...</div>
        ) : filteredVendors.length === 0 ? (
          <div className="empty-state">
            {vendors.length === 0 ? (
              <>
                <p>No vendors registered yet.</p>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => setShowCreateForm(true)}
                >
                  Create your first vendor
                </button>
              </>
            ) : (
              <p>No vendors match your current search or filter.</p>
            )}
          </div>
        ) : (
          <div className="table-wrapper">
            <table className="history-table">
              <thead>
                <tr>
                  <th>Vendor</th>
                  <th>Entity Type</th>
                  <th>Documents</th>
                  <th>Latest Score</th>
                  <th>Status</th>
                  <th>Updated</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {filteredVendors.map((vendor) => (
                  <tr key={vendor.id}>
                    <td>
                      <div className="filename-cell">{vendor.legal_name}</div>
                      <div className="subtle-meta">ID #{vendor.id}</div>
                    </td>
                    <td>
                      <span className="doc-type-chip">{vendor.entity_type}</span>
                    </td>
                    <td>{vendor.document_count}</td>
                    <td>
                      {vendor.latest_score !== null && vendor.latest_score !== undefined ? (
                        <strong>{vendor.latest_score}/100</strong>
                      ) : (
                        <span className="subtle-meta">Not evaluated</span>
                      )}
                    </td>
                    <td>
                      <span className={`status-pill status-${vendor.status.toLowerCase()}`}>
                        {formatStatusLabel(vendor.status)}
                      </span>
                    </td>
                    <td className="timestamp-cell">{formatDateTime(vendor.updated_at)}</td>
                    <td>
                      <button
                        type="button"
                        className="btn-view"
                        onClick={() => onSelectVendor(vendor.id)}
                      >
                        Open
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
