# DocuFlex

A starter web app for custom-size PDF compression and image-to-PDF conversion.

## Requirements
- Python 3.10+
- Node.js 18+
- Ghostscript installed and available as `gs` (Linux/macOS) or `gswin64c` (Windows)

## Run backend
```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --reload
```

## Run frontend
In a second terminal:
```bash
cd frontend
npm install
npm run dev
```
Open the URL printed by Vite (usually http://localhost:5173).

## Notes
- Manual mode accepts a user-entered target in KB or MB.
- The backend tries progressively stronger Ghostscript presets and returns the smallest result that does not exceed the target, if one is achievable. If none reaches the target, it returns the smallest candidate and explains that the target could not be met.
- Compression is lossy for image-heavy PDFs. It cannot guarantee identical quality or an exact target size.
- Files are processed in temporary storage and removed after the response.
- This is a starter implementation, not a hardened public service. Add authentication, rate limits, file-size limits, malware scanning, and isolated workers before public deployment.
