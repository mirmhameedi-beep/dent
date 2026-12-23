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

/// How the shader interpolates the r32Float density. Both give the same trilinear surface.
enum DensitySampling: String {
    case hardwareLinear
    /// Eight unfiltered reads. Required where the GPU cannot filter 32-bit float textures.
    case manualTrilinear
}

final class RockVolumeRenderer: NSObject, MTKViewDelegate {
    let device: MTLDevice
    let queue: MTLCommandQueue
    let densitySampling: DensitySampling
    private var pipeline: MTLRenderPipelineState?
    private(set) var densityTex: MTLTexture?
    private var dummyDensity: MTLTexture?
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
    /// SHA-256 of the bytes in each display texture. Length is not identity.
    private var uploadedColorID: String?
    private var uploadedNormalID: String?
    private var uploadedDetailID: String?
    private(set) var displayUploads = 0
    /// How often the view pushed store state here, which is once per SwiftUI update.
    private(set) var storeSyncs = 0

    /// `forceManualTrilinear` runs the A12-A16 density path on a GPU that could filter natively.
    init?(meta: VolumeMeta, forceManualTrilinear: Bool = false) {
        guard let device = MTLCreateSystemDefaultDevice(),
              let queue = device.makeCommandQueue()
        else { return nil }
        self.device = device
        self.queue = queue
        self.densitySampling = device.supports32BitFloatFiltering && !forceManualTrilinear
            ? .hardwareLinear
            : .manualTrilinear
        self.meta = meta
        self.camera = RockCamera.hero(meta: meta)
        super.init()
        buildPipeline()
        dummyColor = make3D(format: .rgba8Unorm, size: 1)
        dummyNormal = make3D(format: .rgba8Unorm, size: 1)
        dummyDetail = make2D(format: .rgba8Unorm, width: 1, height: 1)
        dummyMarks = make2D(format: .rgba32Float, width: RockMarkPaint.maxMarks, height: 1)
        dummyDensity = make3D(format: .r32Float, size: 1)
        if let dummyDensity {
            // Empty space: until a density arrives the frame is the studio background.
            var px: Float = 0
            dummyDensity.replace(
                region: MTLRegionMake3D(0, 0, 0, 1, 1, 1),
                mipmapLevel: 0,
                slice: 0,
                withBytes: &px,
                bytesPerRow: MemoryLayout<Float>.size,
                bytesPerImage: MemoryLayout<Float>.size
            )
        }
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
        uploadMarks()
        camera.clampToClearBand(meta: meta)
    }

    func mtkView(_ view: MTKView, drawableSizeWillChange size: CGSize) {}

    func draw(in view: MTKView) {
        guard let drawable = view.currentDrawable,
              let pass = view.currentRenderPassDescriptor,
              let buffer = queue.makeCommandBuffer(),
              encodeFrame(into: buffer, pass: pass, size: view.drawableSize)
        else { return }
        buffer.present(drawable)
        buffer.commit()
    }

    /// Encodes one rock frame into `pass`. The screen and the offscreen render tests share this.
    func encodeFrame(into buffer: MTLCommandBuffer, pass: MTLRenderPassDescriptor, size: CGSize) -> Bool {
        uploadIfNeeded()
        camera.clampToClearBand(meta: meta)
        guard let pipeline, let encoder = buffer.makeRenderCommandEncoder(descriptor: pass) else { return false }
        var uniforms = makeUniforms(size: size)
        encoder.setRenderPipelineState(pipeline)
        encoder.setFragmentBytes(&uniforms, length: MemoryLayout<RockUniformsCPU>.stride, index: 0)
        encoder.setFragmentTexture(densityTex ?? dummyDensity, index: 0)
        encoder.setFragmentTexture(colorTex ?? dummyColor, index: 1)
        encoder.setFragmentTexture(detailTex ?? dummyDetail, index: 2)
        encoder.setFragmentTexture(markTex ?? dummyMarks, index: 3)
        encoder.setFragmentTexture(normalTex ?? dummyNormal, index: 4)
        encoder.drawPrimitives(type: .triangle, vertexStart: 0, vertexCount: 3)
        encoder.endEncoding()
        return true
    }

    func makeUniforms(size: CGSize) -> RockUniformsCPU {
        let pbrReady = colorTex != nil && normalTex != nil
        let aspect = Float(max(size.width, 1) / max(size.height, 1))
        let tanHalf = tan(camera.fovYDegrees * .pi / 360)
        return RockUniformsCPU(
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
    }

    func setDensity(_ values: [Float], stamp: String, meta: VolumeMeta) {
        storeSyncs += 1
        density = values
        densityStamp = stamp
        self.meta = meta
        camera.clampToClearBand(meta: meta)
    }

    func setColorVolume(_ asset: DisplayAsset?) {
        uploadRgbaVolume(asset, expectedBytes: RockGenesisAssets.colorByteCount, texture: &colorTex, uploadedID: &uploadedColorID)
    }

    /// Display-only 192^3 world-normal (rgb) + roughness (a). Wrong/missing bytes fail soft.
    func setNormalVolume(_ asset: DisplayAsset?) {
        uploadRgbaVolume(asset, expectedBytes: RockGenesisAssets.normalByteCount, texture: &normalTex, uploadedID: &uploadedNormalID)
    }

    func setDetailPNG(_ asset: DisplayAsset?) {
        guard asset?.sha256 != uploadedDetailID else { return }
        uploadedDetailID = asset?.sha256
        guard let asset else {
            detailTex = nil
            return
        }
        let loader = MTKTextureLoader(device: device)
        let options: [MTKTextureLoader.Option: Any] = [
            .SRGB: false,
            .generateMipmaps: true,
            // The website loads this map through THREE.TextureLoader, which flips V.
            .origin: MTKTextureLoader.Origin.flippedVertically,
            .textureUsage: NSNumber(value: MTLTextureUsage.shaderRead.rawValue),
        ]
        detailTex = try? loader.newTexture(data: asset.data, options: options)
        displayUploads += 1
    }

    func setMarks(_ storeMarks: [RockMark]) {
        marks = RockMarkPaint.fromStoreMarks(storeMarks)
    }

    private func uploadRgbaVolume(
        _ asset: DisplayAsset?,
        expectedBytes: Int,
        texture: inout MTLTexture?,
        uploadedID: inout String?
    ) {
        guard let asset, asset.data.count == expectedBytes else {
            texture = nil
            uploadedID = nil
            return
        }
        if asset.sha256 == uploadedID, texture != nil { return }
        let L = RockGenesisAssets.colorGridL
        let tex = make3D(format: .rgba8Unorm, size: L)
        asset.data.withUnsafeBytes { raw in
            guard let base = raw.baseAddress else { return }
            tex?.replace(
                region: MTLRegionMake3D(0, 0, 0, L, L, L),
                mipmapLevel: 0,
                slice: 0,
                withBytes: base,
                bytesPerRow: L * 4,
                bytesPerImage: L * L * 4
            )
        }
        texture = tex
        uploadedID = tex == nil ? nil : asset.sha256
        displayUploads += 1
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
        // A new texture each time: a frame still on the GPU may be reading the old list.
        let packed = RockMarkPaint.packedList(marks)
        markTex = make2D(format: .rgba32Float, width: RockMarkPaint.maxMarks, height: 1)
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
        guard let vertex = device.makeDefaultLibrary()?.makeFunction(name: "rock_vertex"),
              let fragment = makeDensityFunction("rock_fragment")
        else { return }
        let desc = MTLRenderPipelineDescriptor()
        desc.vertexFunction = vertex
        desc.fragmentFunction = fragment
        desc.colorAttachments[0].pixelFormat = .bgra8Unorm
        pipeline = try? device.makeRenderPipelineState(descriptor: desc)
    }

    /// A shader function specialised for this renderer's density sampling.
    func makeDensityFunction(_ name: String) -> MTLFunction? {
        var manual = densitySampling == .manualTrilinear
        let constants = MTLFunctionConstantValues()
        constants.setConstantValue(&manual, type: .bool, index: 0)
        return try? device.makeDefaultLibrary()?.makeFunction(name: name, constantValues: constants)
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
