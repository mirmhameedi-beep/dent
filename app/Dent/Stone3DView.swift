import SwiftUI
import Metal
import MetalKit
import UIKit

struct Stone3DView: UIViewRepresentable {
    @EnvironmentObject private var store: DentStore

    func makeCoordinator() -> Coordinator {
        Coordinator(store: store)
    }

    func makeUIView(context: Context) -> MTKView {
        let view = MTKView()
        view.backgroundColor = .black
        view.clearColor = MTLClearColor(red: 0.07, green: 0.07, blue: 0.08, alpha: 1)
        view.framebufferOnly = true
        view.colorPixelFormat = .bgra8Unorm
        view.isPaused = false
        view.enableSetNeedsDisplay = false
        view.preferredFramesPerSecond = 30
        view.isUserInteractionEnabled = true
        view.isAccessibilityElement = true
        view.accessibilityLabel = "Physical rock"
        view.accessibilityHint = "Drag to rotate. Tap the visible rock surface to strike."
        view.accessibilityTraits = .allowsDirectInteraction

        context.coordinator.attach(view: view)
        view.addGestureRecognizer(
            UIPanGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.onPan(_:)))
        )
        view.addGestureRecognizer(
            UIPinchGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.onPinch(_:)))
        )
        view.addGestureRecognizer(
            UITapGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.onTap(_:)))
        )
        context.coordinator.syncFromStore()
        return view
    }

    func updateUIView(_ uiView: MTKView, context: Context) {
        context.coordinator.store = store
        context.coordinator.syncFromStore()
    }

    @MainActor
    final class Coordinator: NSObject {
        var store: DentStore
        private weak var mtkView: MTKView?
        private var renderer: RockVolumeRenderer?
        private var velYaw: CGFloat = 0
        private var velPitch: CGFloat = 0
        private var displayLink: CADisplayLink?

        init(store: DentStore) {
            self.store = store
        }

        func attach(view: MTKView) {
            mtkView = view
            let meta = RockGenesisAssets.displayMeta(store)
            guard let renderer = RockVolumeRenderer(meta: meta) else { return }
            self.renderer = renderer
            view.device = renderer.device
            view.delegate = renderer
        }

        func syncFromStore() {
            guard let renderer else { return }
            let meta = RockGenesisAssets.displayMeta(store)
            let density = RockGenesisAssets.displayDensity(store)
            let stamp = "\(store.stateVersion):\(store.densityEpoch ?? ""):\(density.count):\(store.densityReady)"
            renderer.setDensity(density, stamp: stamp, meta: meta)
            renderer.setColorVolume(RockGenesisAssets.displayColor(store))
            renderer.setNormalVolume(RockGenesisAssets.displayNormal(store))
            renderer.setDetailPNG(RockGenesisAssets.displayDetail(store))
            renderer.setMarks(store.marks)
        }

        @objc func onPan(_ gesture: UIPanGestureRecognizer) {
            guard let renderer else { return }
            stopInertia()
            switch gesture.state {
            case .changed:
                let translation = gesture.translation(in: gesture.view)
                gesture.setTranslation(.zero, in: gesture.view)
                renderer.camera.orbit(dx: Float(translation.x), dy: Float(translation.y))
            case .ended:
                let velocity = gesture.velocity(in: gesture.view)
                let frameVelYaw = CGFloat(velocity.x) / 60
                let frameVelPitch = CGFloat(velocity.y) / 60
                if abs(frameVelYaw) > 5e-2 || abs(frameVelPitch) > 3e-2 {
                    velYaw = frameVelYaw
                    velPitch = frameVelPitch
                    startInertia()
                }
            default:
                break
            }
        }

        private func startInertia() {
            let link = CADisplayLink(target: self, selector: #selector(stepInertia))
            link.add(to: .main, forMode: .common)
            displayLink = link
        }

        private func stopInertia() {
            displayLink?.invalidate()
            displayLink = nil
            velYaw = 0
            velPitch = 0
        }

        @objc private func stepInertia() {
            guard let renderer else { stopInertia(); return }
            renderer.camera.orbit(dx: Float(velYaw), dy: Float(velPitch))
            velYaw *= 0.93
            velPitch *= 0.93
            if abs(velYaw) < 5e-3 && abs(velPitch) < 3e-3 {
                stopInertia()
            }
        }

        @objc func onPinch(_ gesture: UIPinchGestureRecognizer) {
            guard let renderer else { return }
            switch gesture.state {
            case .changed:
                renderer.camera.zoom(scale: Float(gesture.scale), meta: renderer.meta)
                gesture.scale = 1
            default:
                break
            }
        }

        @objc func onTap(_ gesture: UITapGestureRecognizer) {
            guard let mtkView, let renderer else { return }
            // Bundled / static genesis may be on screen, but a tap must pick live density only.
            guard store.densityReady,
                  store.density.count == renderer.meta.densityCount,
                  let epoch = store.densityEpoch, !epoch.isEmpty else {
                store.strikeStatus = "Rock is still loading. Nothing was spent."
                return
            }
            let location = gesture.location(in: mtkView)
            let ray = renderer.camera.ray(viewSize: mtkView.bounds.size, tap: location)
            let hit = RockVolumePicker.pickIsoHit(
                rayOrigin: ray.origin,
                rayDirection: ray.direction,
                density: store.density,
                meta: renderer.meta
            )
            guard let aim = RockVolumePicker.strikeAim(from: hit, toolK: store.selectedToolK) else { return }
            let before = store.pendingCount
            store.enqueueStrike(aim)
            if store.pendingCount > before {
                UIImpactFeedbackGenerator(style: .rigid).impactOccurred()
            }
        }
    }
}
