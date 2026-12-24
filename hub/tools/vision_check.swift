// Classificação de cena offline no macOS (Vision framework) para o filtro de AVISO do hub.
// Uso: swift vision_check.swift <foto.jpg>
// Saída: JSON {"ok":true,"labels":[{"label":"ceiling","confidence":0.42}, ...]} com os 12 primeiros rótulos.
import Foundation
import Vision
import AppKit

let args = CommandLine.arguments
guard args.count > 1 else { print("{\"ok\":false,\"error\":\"uso: vision_check.swift <foto>\"}"); exit(2) }
let path = args[1]
guard let img = NSImage(contentsOfFile: path), let tiff = img.tiffRepresentation,
      let bmp = NSBitmapImageRep(data: tiff), let cg = bmp.cgImage else {
    print("{\"ok\":false,\"error\":\"falha ao carregar imagem\"}"); exit(1)
}
let req = VNClassifyImageRequest()
let handler = VNImageRequestHandler(cgImage: cg, options: [:])
do {
    try handler.perform([req])
} catch {
    print("{\"ok\":false,\"error\":\"vision falhou: \\(error.localizedDescription)\"}"); exit(1)
}
let obs: [VNClassificationObservation] = req.results ?? []
var labels: [[String: Any]] = []
for o in obs.prefix(12) {
    labels.append(["label": o.identifier, "confidence": Double(o.confidence)])
}
let obj: [String: Any] = ["ok": true, "labels": labels, "count": obs.count]
let data = try JSONSerialization.data(withJSONObject: obj, options: [])
print(String(data: data, encoding: .utf8)!)
