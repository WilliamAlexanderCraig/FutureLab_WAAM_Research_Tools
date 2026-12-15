// Render PDF pages to PNG images with macOS's own PDF engine (PDFKit), for OCR of scanned papers.
// Usage: swift render_pages.swift <pdf> <out_dir> <dpi> [page numbers, 1-based; default all]
import Foundation
import PDFKit
import AppKit

let args = CommandLine.arguments
guard args.count >= 4, let doc = PDFDocument(url: URL(fileURLWithPath: args[1])), let dpi = Double(args[3]) else {
    FileHandle.standardError.write("usage: render_pages.swift <pdf> <out_dir> <dpi> [pages...]\n".data(using: .utf8)!)
    exit(2)
}
let outDir = URL(fileURLWithPath: args[2])
let pages = args.count > 4 ? args[4...].compactMap { Int($0) } : Array(1...doc.pageCount)
let scale = dpi / 72.0
for n in pages where n >= 1 && n <= doc.pageCount {
    guard let page = doc.page(at: n - 1) else { continue }
    let box = page.bounds(for: .mediaBox)
    let w = Int(box.width * scale), h = Int(box.height * scale)
    guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                              space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue) else { continue }
    ctx.setFillColor(gray: 1, alpha: 1)
    ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
    ctx.scaleBy(x: scale, y: scale)
    ctx.translateBy(x: -box.origin.x, y: -box.origin.y)
    page.draw(with: .mediaBox, to: ctx)
    guard let img = ctx.makeImage() else { continue }
    let rep = NSBitmapImageRep(cgImage: img)
    let url = outDir.appendingPathComponent(String(format: "page-%03d.png", n))
    try? rep.representation(using: .png, properties: [:])?.write(to: url)
    print(url.path)
}
