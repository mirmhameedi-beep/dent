import Foundation
import Metal
import MetalKit
import simd
import UIKit

struct RockUniformsCPU {
    var origin: SIMD4<Float>
    var span: SIMD4<Float>
    var camPos: SIMD4<Float>
    var camRight: SIMD4<Float>
    var camUp: SIMD4<Float>
    var camForward: SIMD4<Float>
    var resolution: SIMD4<Float>
    var iso: Float
    var gridL: Float
    var markCount: Float
    var hasColor: Float
    var hasDetail: Float
    var hasDent: Float
    var colorGamma: Float
    var colorGain: Float
    var normEps: Float
    var edgeAA: Float
    var colorContrast: Float
    var colorMean: Float
    var colorSat: Float
    var underLift: Float
    var detailAmp: Float
    var detailBump: Float
    var detailScale: Float
    var geometryOnly: Float
    var hasNormal: Float
    var sharp: Float
}

final class RockVolumeRenderer: NSObject, MTKViewDelegate {
    let device: MTLDevice
    private let queue: MTLCommandQueue
    private var pipeline: MTLRenderPipelineState?
    private var densityTex: MTLTexture?
    private var colorTex: MTLTexture?
    private var normalTex: MTLTexture?
    private var detailTex: MTLTexture?
    private var markTex: MTLTexture?
    private var dummyColor: MTLTexture?
    private var dummyNormal: MTLTexture?
    private var dummyDetail: MTLTexture?
    private var dummyMarks: MTLTexture?

    var camera: RockCamera
    var meta: VolumeMeta
    var density: [Float] = []
    var marks: [RockMarkPaint.PaintMark] = []
    var densityStamp: String = ""
    private var uploadedDensityStamp = ""
    private var uploadedMarkStamp = ""
    private var uploadedColorBytes = -1
    private var uploadedNormalBytes = -1
    private var uploadedDetailBytes = -1

    init?(meta: VolumeMeta) {
        guard let device = MTLCreateSystemDefaultDevice(),
              let queue = device.makeCommandQueue()
        else { return nil }
        self.device = device
        self.queue = queue
        self.meta = meta
        self.camera = RockCamera.hero(meta: meta)
        super.init()
        buildPipeline()
        dummyColor = make3D(format: .rgba8Unorm, size: 1)
        dummyNormal = make3D(format: .rgba8Unorm, size: 1)
        dummyDetail = make2D(format: .rgba8Unorm, width: 1, height: 1)
        dummyMarks = make2D(format: .rgba32Float, width: RockMarkPaint.maxMarks, height: 1)
        if let dummyColor {
            var px: [UInt8] = [128, 128, 128, 255]
            dummyColor.replace(
                region: MTLRegionMake3D(0, 0, 0, 1, 1, 1),
                mipmapLevel: 0,
                slice: 0,
                withBytes: &px,
                bytesPerRow: 4,
                bytesPerImage: 4
            )
        }
        if let dummyNormal {
            // Website dummy: encoded +Y world normal and mid roughness. Never sampled for PBR
            // until a real 192^3 volume is uploaded (hasNormal stays 0).
            var px: [UInt8] = [128, 255, 128, 200]
            dummyNormal.replace(
                region: MTLRegionMake3D(0, 0, 0, 1, 1, 1),
                mipmapLevel: 0,
                slice: 0,
                withBytes: &px,
                bytesPerRow: 4,
                bytesPerImage: 4
            )
        }
        if let dummyDetail {
            var px: [UInt8] = [128, 128, 128, 255]
            dummyDetail.replace(
                region: MTLRegionMake2D(0, 0, 1, 1),
                mipmapLevel: 0,
                withBytes: &px,
                bytesPerRow: 4
            )
        }
        markTex = dummyMarks
        uploadMarks()
        camera.clampToClearBand(meta: meta)
    }

    func mtkView(_ view: MTKView, drawableSizeWillChange size: CGSize) {}

    func draw(in view: MTKView) {
        uploadIfNeeded()
        camera.clampToClearBand(meta: meta)
        guard let pipeline,
              let drawable = view.currentDrawable,
              let pass = view.currentRenderPassDescriptor,
              let buffer = queue.makeCommandBuffer(),
              let encoder = buffer.makeRenderCommandEncoder(descriptor: pass)
        else { return }

        let pbrReady = colorTex != nil && normalTex != nil
        let size = view.drawableSize
        let aspect = Float(max(size.width, 1) / max(size.height, 1))
        let tanHalf = tan(camera.fovYDegrees * .pi / 360)
        var uniforms = RockUniformsCPU(
            origin: SIMD4(Float(meta.origin[0]), Float(meta.origin[1]), Float(meta.origin[2]), 0),
            span: SIMD4(Float(meta.span[0]), Float(meta.span[1]), Float(meta.span[2]), 0),
            camPos: SIMD4(camera.position, 0),
            camRight: SIMD4(camera.right, 0),
            camUp: SIMD4(camera.up, 0),
            camForward: SIMD4(camera.forward, 0),
            resolution: SIMD4(Float(size.width), Float(size.height), tanHalf, aspect),
            iso: Float(meta.isoLevel),
            gridL: Float(meta.gridL),
            markCount: Float(marks.count),
            hasColor: colorTex == nil ? 0 : 1,
            hasDetail: detailTex == nil ? 0 : 1,
            hasDent: marks.isEmpty ? 0 : 1,
            colorGamma: 1,
            colorGain: pbrReady ? 1 : 0.8,
            normEps: 0.003,
            edgeAA: 1,
            colorContrast: pbrReady ? 1 : 0.6,
            colorMean: 0.36,
            colorSat: pbrReady ? 1 : 0.85,
            underLift: 0.6,
            detailAmp: 0.10,
            detailBump: 0.0035,
            detailScale: 2.2,
            geometryOnly: 0,
            hasNormal: pbrReady ? 1 : 0,
            sharp: pbrReady ? 1 : 0
        )

        encoder.setRenderPipelineState(pipeline)
        encoder.setFragmentBytes(&uniforms, length: MemoryLayout<RockUniformsCPU>.stride, index: 0)
        encoder.setFragmentTexture(densityTex, index: 0)
        encoder.setFragmentTexture(colorTex ?? dummyColor, index: 1)
        encoder.setFragmentTexture(detailTex ?? dummyDetail, index: 2)
        encoder.setFragmentTexture(markTex ?? dummyMarks, index: 3)
        encoder.setFragmentTexture(normalTex ?? dummyNormal, index: 4)
        encoder.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
        encoder.endEncoding()
        buffer.present(drawable)
        buffer.commit()
    }

    func setDensity(_ values: [Float], stamp: String, meta: VolumeMeta) {
        density = values
        densityStamp = stamp
        self.meta = meta
        camera.clampToClearBand(meta: meta)
    }

    func setColorVolume(_ data: Data?) {
        colorTex = uploadRgbaVolume(data, expectedBytes: RockGenesisAssets.colorByteCount, previous: colorTex, uploadedBytes: &uploadedColorBytes)
    }

    /// Display-only 192^3 world-normal (rgb) + roughness (a). Wrong/missing bytes fail soft.
    func setNormalVolume(_ data: Data?) {
        normalTex = uploadRgbaVolume(data, expectedBytes: RockGenesisAssets.normalByteCount, previous: normalTex, uploadedBytes: &uploadedNormalBytes)
    }

    func setDetailPNG(_ data: Data?) {
        guard let data, !data.isEmpty else {
            detailTex = nil
            uploadedDetailBytes = 0
            return
        }
        if data.count == uploadedDetailBytes, detailTex != nil { return }
        let loader = MTKTextureLoader(device: device)
        let options: [MTKTextureLoader.Option: Any] = [
            .SRGB: false,
            .generateMipmaps: true,
            .textureUsage: NSNumber(value: MTLTextureUsage.shaderRead.rawValue),
        ]
        detailTex = try? loader.newTexture(data: data, options: options)
        uploadedDetailBytes = data.count
    }

    func setMarks(_ storeMarks: [RockMark]) {
        marks = RockMarkPaint.fromStoreMarks(storeMarks)
        uploadMarks()
    }

    private func uploadRgbaVolume(
        _ data: Data?,
        expectedBytes: Int,
        previous: MTLTexture?,
        uploadedBytes: inout Int
    ) -> MTLTexture? {
        guard let data, data.count == expectedBytes else {
            uploadedBytes = 0
            return nil
        }
        if data.count == uploadedBytes, previous != nil { return previous }
        let L = RockGenesisAssets.colorGridL
        let tex = make3D(format: .rgba8Unorm, size: L)
        var uploaded = false
        data.withUnsafeBytes { raw in
            guard let base = raw.baseAddress else { return }
            tex?.replace(
                region: MTLRegionMake3D(0, 0, 0, L, L, L),
                mipmapLevel: 0,
                slice: 0,
                withBytes: base,
                bytesPerRow: L * 4,
                bytesPerImage: L * L * 4
            )
            uploaded = tex != nil
        }
        uploadedBytes = uploaded ? data.count : 0
        return uploaded ? tex : nil
    }

    private func uploadIfNeeded() {
        if densityStamp != uploadedDensityStamp || densityTex == nil {
            uploadDensity()
        }
        if markStamp() != uploadedMarkStamp {
            uploadMarks()
        }
    }

    private func uploadDensity() {
        let L = meta.gridL
        guard density.count == meta.densityCount else { return }
        let tex = make3D(format: .r32Float, size: L)
        density.withUnsafeBytes { raw in
            guard let base = raw.baseAddress else { return }
            tex?.replace(
                region: MTLRegionMake3D(0, 0, 0, L, L, L),
                mipmapLevel: 0,
                slice: 0,
                withBytes: base,
                bytesPerRow: L * MemoryLayout<Float>.size,
                bytesPerImage: L * L * MemoryLayout<Float>.size
            )
        }
        densityTex = tex
        uploadedDensityStamp = densityStamp
    }

    private func uploadMarks() {
        let packed = RockMarkPaint.packedList(marks)
        if markTex == nil {
            markTex = make2D(format: .rgba32Float, width: RockMarkPaint.maxMarks, height: 1)
        }
        packed.withUnsafeBytes { raw in
            guard let base = raw.baseAddress else { return }
            markTex?.replace(
                region: MTLRegionMake2D(0, 0, RockMarkPaint.maxMarks, 1),
                mipmapLevel: 0,
                withBytes: base,
                bytesPerRow: RockMarkPaint.maxMarks * 4 * MemoryLayout<Float>.size
            )
        }
        uploadedMarkStamp = markStamp()
    }

    private func markStamp() -> String {
        marks.map { "\($0.x),\($0.y),\($0.z),\($0.rd)" }.joined(separator: ";")
    }

    private func buildPipeline() {
        guard let library = device.makeDefaultLibrary(),
              let vertex = library.makeFunction(name: "rock_vertex"),
              let fragment = library.makeFunction(name: "rock_fragment")
        else { return }
        let desc = MTLRenderPipelineDescriptor()
        desc.vertexFunction = vertex
        desc.fragmentFunction = fragment
        desc.colorAttachments[0].pixelFormat = .bgra8Unorm
        pipeline = try? device.makeRenderPipelineState(descriptor: desc)
    }

    private func make3D(format: MTLPixelFormat, size: Int) -> MTLTexture? {
        let desc = MTLTextureDescriptor()
        desc.textureType = .type3D
        desc.pixelFormat = format
        desc.width = size
        desc.height = size
        desc.depth = size
        desc.mipmapLevelCount = 1
        desc.usage = [.shaderRead]
        desc.storageMode = .shared
        return device.makeTexture(descriptor: desc)
    }

    private func make2D(format: MTLPixelFormat, width: Int, height: Int) -> MTLTexture? {
        let desc = MTLTextureDescriptor.texture2DDescriptor(
            pixelFormat: format,
            width: width,
            height: height,
            mipmapped: false
        )
        desc.usage = [.shaderRead]
        desc.storageMode = .shared
        return device.makeTexture(descriptor: desc)
    }
}

private extension SIMD4 where Scalar == Float {
    init(_ v: SIMD3<Float>, _ w: Float) {
        self.init(v.x, v.y, v.z, w)
    }
}
