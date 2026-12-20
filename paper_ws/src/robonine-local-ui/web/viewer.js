/* SO-ARM101 3D URDF 查看器（three.js + urdf-loader，本地 vendored 资源） */
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import URDFLoader from 'urdf-loader'

export const JOINT_NAMES = ['shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll', 'gripper']

export class ArmViewer {
  constructor(canvas) {
    this.canvas = canvas
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: false })
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
    this.renderer.outputColorSpace = THREE.SRGBColorSpace
    this.scene = new THREE.Scene()
    this.scene.background = new THREE.Color(0x0b0f14)
    this.camera = new THREE.PerspectiveCamera(45, 1, 0.01, 20)
    this.camera.up.set(0, 0, 1)          // 让 URDF 的 Z 轴朝上，视角更符合直觉
    this.controls = new OrbitControls(this.camera, canvas)
    this.controls.target.set(0.18, 0, 0.14)
    this.setView('side')
    this.controls.enableDamping = true
    this.controls.dampingFactor = 0.08
    this.controls.update()

    this.scene.add(new THREE.HemisphereLight(0xcfe6ff, 0x1a2430, 1.15))
    const key = new THREE.DirectionalLight(0xffffff, 1.6)
    key.position.set(1.5, -1.5, 2.5)
    this.scene.add(key)
    const fill = new THREE.DirectionalLight(0x8fb4ff, 0.5)
    fill.position.set(-1.5, 1.5, 1.0)
    this.scene.add(fill)

    const grid = new THREE.GridHelper(2, 20, 0x22303f, 0x18222d)
    grid.rotation.x = Math.PI / 2          // 网格放到 XY 平面（URDF Z 朝上）
    this.scene.add(grid)
    const axes = new THREE.AxesHelper(0.22)
    axes.position.set(0, 0, 0)
    this.scene.add(axes)

    this.robot = null
    this.targetAngles = null
    this._raf = null
    this._resize()
    window.addEventListener('resize', () => this._resize())
    this._tick = this._tick.bind(this)
    this._raf = requestAnimationFrame(this._tick)
  }

  setView(name = 'side') {
    const views = {
      side:  { pos: [0.18, -1.55, 0.32], target: [0.18, 0, 0.14] },   // 与实物照片同视角
      iso:   { pos: [1.05, -1.15, 0.92], target: [0.15, 0, 0.12] },
      top:   { pos: [0.18, -0.01, 1.75], target: [0.18, 0, 0.10] },
    }
    const v = views[name] || views.side
    this.camera.position.set(...v.pos)
    this.controls.target.set(...v.target)
    this.controls.update()
  }

  _resize() {
    const w = this.canvas.clientWidth || 640
    const h = this.canvas.clientHeight || 420
    this.renderer.setSize(w, h, false)
    this.camera.aspect = w / h
    this.camera.updateProjectionMatrix()
  }

  _tick() {
    if (this.robot && this.targetAngles) {
      for (const name of JOINT_NAMES) {
        const target = this.targetAngles[name]
        if (target == null) continue
        // 注意：本仓库 urdf-loader 的 jointValue 是数组（如 [0.35]），不是标量；
        // 直接与 target 做算术会变成字符串拼接，导致关节只停留在首帧姿态。
        const jv = this.robot.joints[name]?.jointValue
        const current = Array.isArray(jv) ? Number(jv[0]) : Number(jv)
        const base = Number.isFinite(current) ? current : target
        const next = base + (target - base) * 0.22
        this.robot.setJointValue(name, Math.abs(target - next) < 1e-4 ? target : next)
      }
    }
    this.controls.update()
    this.renderer.render(this.scene, this.camera)
    this._raf = requestAnimationFrame(this._tick)
  }

  async load(url) {
    const loader = new URDFLoader()
    loader.packages = ''
    const robot = await new Promise((resolve, reject) => loader.load(url, resolve, undefined, reject))
    robot.rotation.x = 0
    if (this.robot) this.scene.remove(this.robot)
    this.robot = robot
    this.scene.add(robot)
    this.targetAngles = null
    return robot
  }

  setPose(angles, { animate = true } = {}) {
    if (!this.robot) return
    if (!animate) {
      for (const name of JOINT_NAMES) if (angles[name] != null) this.robot.setJointValue(name, angles[name])
      this.targetAngles = null
    } else {
      this.targetAngles = { ...angles }
    }
  }

  dispose() {
    if (this._raf) cancelAnimationFrame(this._raf)
    this.controls?.dispose?.()
    this.renderer?.dispose?.()
  }
}
