# CV PDF Feature

"Export PDF" for a CV. `downloadCvTextPdf({ name, content })` renders the CV text with react-pdf and saves "<name>.pdf" (`getCvPdfFileName` → `toSafeFileName` in `@/shared/lib`: only `/ \ : * ? " < > |` and control characters become "_", Cyrillic kept, blank → "CV").

- `CvTextDocument` renders the block model from `parseCvMarkdown` (`@/entities/cv`), the same one the preview uses — never parse Markdown here. Empty text → only the CV name as a title; otherwise the name is not printed.
- Everything heavy is lazy: react-pdf, the document and `register-cv-fonts.ts` are dynamic imports inside `downloadCvTextPdf`. Do not import `ui/cv-text-document` or `lib/register-cv-fonts` statically from anywhere else, or the fonts and react-pdf land in the main chunk.
- `countCvPdfPages(content)` (backlog: 2-page CV): renders the same document off-screen and counts its A4 pages (`/Type /Page` objects). Same lazy imports; renders run one at a time and are cached per text (20 texts); a failed render rejects and is not cached (it only drops its own cache entry). An optional `AbortSignal` skips a render still waiting in the queue. The chat page hands it to the whole-CV card (`CvPageCounterProvider` in `features/chat-interface`).
- Layout is dense (9.5 pt Noto Sans, line height 1.15, 12 mm margins, 2 pt paragraph gaps): a ~15k-char CV takes about 3 A4 pages. The backend's 2-page character budget (`WHOLE_CV_MAX_CHARS` in `backend/app/services/whole_cv_check.py`) was measured on these values; re-measure it when they change.
- Kept as is next to "Download HTML" (`features/cv-html-export`, backlog #11); it does NOT use the designed layout. The download goes through `triggerFileDownload` (`@/shared/lib`).
- Fonts: Noto Sans Regular/Bold/Italic/BoldItalic (Latin + Cyrillic) from `@/shared/assets/fonts` via Vite `?url`, OFL licence beside them. Hyphenation is turned off (words are never split).
