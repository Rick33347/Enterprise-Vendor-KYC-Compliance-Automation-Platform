import { useEffect, useState } from "react";
import Sidebar from "./components/Sidebar";
import DashboardPage from "./pages/DashboardPage";
import UploadPage from "./pages/UploadPage";
import HistoryPage from "./pages/HistoryPage";
import ReportDetailPage from "./pages/ReportDetailPage";
import VendorsPage from "./pages/VendorsPage";
import VendorDetailPage from "./pages/VendorDetailPage";
import "./App.css";
import { API_BASE } from "./config";

export default function App() {
  const [activePage, setActivePage] = useState("dashboard");
  const [history, setHistory] = useState([]);
  const [vendors, setVendors] = useState([]);
  const [vendorsLoading, setVendorsLoading] = useState(false);
  const [selectedReport, setSelectedReport] = useState(null);
  const [selectedVendorId, setSelectedVendorId] = useState(null);
  const [theme, setTheme] = useState(() => localStorage.getItem("theme") || "light");

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("theme", theme);
  }, [theme]);

  const toggleTheme = () => {
    setTheme((prev) => (prev === "light" ? "dark" : "light"));
  };

  const fetchHistory = async () => {
    try {
      const res = await fetch(`${API_BASE}/history`);
      if (res.ok) {
        const data = await res.json();
        setHistory(data);
      }
    } catch (err) {
      console.error("Failed to fetch history:", err);
    }
  };

  const fetchVendors = async () => {
    setVendorsLoading(true);
    try {
      const res = await fetch(`${API_BASE}/vendors`);
      if (res.ok) {
        const data = await res.json();
        setVendors(data);
      }
    } catch (err) {
      console.error("Failed to fetch vendors:", err);
    } finally {
      setVendorsLoading(false);
    }
  };

  useEffect(() => {
    fetchHistory();
    fetchVendors();
  }, []);

  const handleSelectHistoryItem = (item) => {
    setSelectedReport({
      id: item.id,
      filename: item.filename,
      created_at: item.created_at,
      status: item.status,
      compliance_score: item.compliance_score,
      flags: item.flags || [],
      extracted_data: {
        organization_name: item.organization_name,
        document_type: item.document_type,
        important_dates: item.important_dates || [],
        confidence_score: item.confidence_score,
      },
    });
    setActivePage("report");
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const handleSelectVendor = (vendorId) => {
    setSelectedVendorId(vendorId);
    setActivePage("vendorDetail");
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const handleEvaluationComplete = (report) => {
    setSelectedReport(report);
    fetchHistory();
    setActivePage("report");
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  return (
    <div className="app-shell">
      <Sidebar
        activePage={activePage}
        onNavigate={setActivePage}
        historyCount={history.length}
        vendorCount={vendors.length}
        theme={theme}
        onToggleTheme={toggleTheme}
      />

      <main className="main-workspace">
        {activePage === "dashboard" && (
          <DashboardPage
            history={history}
            onNavigate={setActivePage}
            onSelectReport={handleSelectHistoryItem}
          />
        )}

        {activePage === "vendors" && (
          <VendorsPage
            vendors={vendors}
            loading={vendorsLoading}
            onSelectVendor={handleSelectVendor}
            onVendorsChanged={fetchVendors}
          />
        )}

        {activePage === "vendorDetail" && (
          <VendorDetailPage
            vendorId={selectedVendorId}
            onBack={() => setActivePage("vendors")}
            onVendorUpdated={fetchVendors}
          />
        )}

        {activePage === "upload" && (
          <UploadPage onEvaluationComplete={handleEvaluationComplete} />
        )}

        {activePage === "history" && (
          <HistoryPage
            history={history}
            onSelectReport={handleSelectHistoryItem}
          />
        )}

        {activePage === "report" && (
          <ReportDetailPage
            report={selectedReport}
            onBack={() => setActivePage("history")}
          />
        )}
      </main>
    </div>
  );
}
