import React, { useState } from "react";
import { createRoot } from "react-dom/client";
import {
  FileText, FileImage, UploadCloud, Download, ShieldCheck, Zap,
  RefreshCw, FileSpreadsheet, Presentation, FileType2
} from "lucide-react";
import "./style.css";

const API = import.meta.env.VITE_API_URL || "http://127.0.0.1:8000";
const DOCUMENT_TYPES = ".pdf,.docx,.doc,.xlsx,.xls,.pptx,.ppt";

function App() {
  const [tab, setTab] = useState("resize");
  const [file, setFile] = useState(null);
  const [images, setImages] = useState([]);
  const [size, setSize] = useState("500");
  const [unit, setUnit] = useState("KB");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [downloadUrl, setDownloadUrl] = useState("");
  const [downloadName, setDownloadName] = useState("");

  const resetResult = () => {
    setMessage("");
    if (downloadUrl) URL.revokeObjectURL(downloadUrl);
    setDownloadUrl("");
    setDownloadName("");
  };

  async function resizeDocument(e) {
    e.preventDefault();
    if (!file) {
      setMessage("Choose a document first.");
      return;
    }
    if (!size || Number(size) <= 0) {
      setMessage("Enter a target size greater than zero.");
      return;
    }

    setBusy(true);
    resetResult();
    const body = new FormData();
    body.append("file", file);
    body.append("target_size", size);
    body.append("unit", unit);

    try {
      const response = await fetch(`${API}/resize-document`, {
        method: "POST",
        body,
      });
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(error.detail || `Request failed (${response.status}).`);
      }

      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const outputBytes = Number(response.headers.get("X-Output-Bytes") || blob.size);
      const reached = response.headers.get("X-Target-Reached") === "true";
      const outputFilename = response.headers.get("X-Output-Filename")
        || fallbackOutputName(file.name);

      setDownloadUrl(url);
      setDownloadName(outputFilename);
      setMessage(
        `${reached ? "Target size reached." : "The requested size was not achievable without more quality/content loss."} Output: ${formatBytes(outputBytes)}.`
      );
    } catch (error) {
      setMessage(error.message || "Could not connect to the DocuFlex backend.");
    } finally {
      setBusy(false);
    }
  }

  async function convertImages(e) {
    e.preventDefault();
    if (!images.length) {
      setMessage("Choose one or more images first.");
      return;
    }

    setBusy(true);
    resetResult();
    const body = new FormData();
    images.forEach((image) => body.append("files", image));

    try {
      const response = await fetch(`${API}/images-to-pdf`, {
        method: "POST",
        body,
      });
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(error.detail || `Request failed (${response.status}).`);
      }
      const blob = await response.blob();
      setDownloadUrl(URL.createObjectURL(blob));
      setDownloadName("images-to-pdf.pdf");
      setMessage(`${images.length} image(s) converted into one PDF.`);
    } catch (error) {
      setMessage(error.message || "Could not connect to the DocuFlex backend.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="shell">
      <header className="topbar">
        <div className="brand">
          <div className="brandIcon"><FileText size={22} /></div>
          <span>Docu<span>Flex</span></span>
        </div>
        <div className="secure"><ShieldCheck size={16} /> Files processed temporarily</div>
      </header>

      <section className="hero">
        <div className="eyebrow"><Zap size={14} /> DOCUMENT TOOLS, SIMPLIFIED</div>
        <h1>Make every file<br /><em>fit your needs.</em></h1>
        <p>Resize PDF and Office documents to a custom target size, or turn images into a PDF.</p>
      </section>

      <section className="workspace">
        <div className="tabs">
          <button className={tab === "resize" ? "active" : ""} onClick={() => { setTab("resize"); resetResult(); }}>
            <FileText size={17} /> Document resizer
          </button>
          <button className={tab === "convert" ? "active" : ""} onClick={() => { setTab("convert"); resetResult(); }}>
            <FileImage size={17} /> Images to PDF
          </button>
        </div>

        {tab === "resize" ? (
          <form onSubmit={resizeDocument}>
            <label className="sectionLabel">01 — SELECT YOUR DOCUMENT</label>
            <label className="dropzone">
              <input
                type="file"
                accept={DOCUMENT_TYPES}
                onChange={(event) => { setFile(event.target.files?.[0] || null); resetResult(); }}
              />
              <UploadCloud size={27} />
              <strong>{file ? file.name : "Drop your document here or browse"}</strong>
              <small>{file ? formatBytes(file.size) : "PDF · DOC/DOCX · XLS/XLSX · PPT/PPTX · Maximum 50 MB"}</small>
            </label>

            <div className="formatHints">
              <span><FileText size={15} /> PDF / Word</span>
              <span><FileSpreadsheet size={15} /> Excel</span>
              <span><Presentation size={15} /> PowerPoint</span>
            </div>

            <label className="sectionLabel">02 — ENTER YOUR DESIRED OUTPUT SIZE</label>
            <div className="targetRow">
              <input
                aria-label="Desired output size"
                type="number"
                min="0.01"
                step="any"
                value={size}
                onChange={(event) => setSize(event.target.value)}
                placeholder="Type a number"
              />
              <select value={unit} onChange={(event) => setUnit(event.target.value)}>
                <option>KB</option>
                <option>MB</option>
              </select>
            </div>
            <p className="hint">
              Type any target, such as 250 KB, 1 MB or 3.5 MB. DocuFlex will optimize supported document content and return the closest achievable size.
            </p>
            <button className="primary" disabled={busy}>
              {busy ? <><RefreshCw className="spin" size={17} /> Processing…</> : "Resize document"}
            </button>
          </form>
        ) : (
          <form onSubmit={convertImages}>
            <label className="sectionLabel">01 — SELECT YOUR IMAGES</label>
            <label className="dropzone">
              <input
                type="file"
                accept="image/jpeg,image/png,image/webp"
                multiple
                onChange={(event) => { setImages(Array.from(event.target.files || [])); resetResult(); }}
              />
              <UploadCloud size={27} />
              <strong>{images.length ? `${images.length} image(s) selected` : "Drop images here or browse"}</strong>
              <small>JPG · PNG · WEBP · Multiple images supported</small>
            </label>
            <p className="hint">Images are placed in one PDF in the order selected. Each image becomes a page.</p>
            <button className="primary" disabled={busy}>
              {busy ? "Converting…" : "Convert images to PDF"}
            </button>
          </form>
        )}

        {message && <div className="notice">{message}</div>}
        {downloadUrl && (
          <a className="download" href={downloadUrl} download={downloadName}>
            <Download size={18} /> Download {downloadName}
          </a>
        )}
      </section>

      <footer>
        <span>DOCUFLEX</span>
        <span>PDF · Word · Excel · PowerPoint</span>
      </footer>
    </main>
  );
}

function fallbackOutputName(name) {
  const parts = name.split(".");
  const ext = parts.length > 1 ? parts.pop() : "file";
  return `${parts.join(".") || "document"}_resized.${ext}`;
}

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), 3);
  return `${(bytes / Math.pow(1024, index)).toFixed(2)} ${units[index]}`;
}

createRoot(document.getElementById("root")).render(<App />);
