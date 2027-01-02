The ES modules are from html2pdf.js 0.14.0 (npm, src). Only the imports of
jsPDF, DOMPurify and html2canvas were changed to use the globals loaded
in _pdf_local.html. The entry point at ../html2pdf.bundle.min.js imports
index.js. Keep these files together when updating the library.

The three standalone scripts are the unmodified distributions of jsPDF
4.2.1 (dist/jspdf.umd.min.js), DOMPurify 3.5.3 (dist/purify.min.js) and
html2canvas 1.4.1 (dist/html2canvas.min.js) from npm. License files for
all four libraries are next to the scripts in vendor.
