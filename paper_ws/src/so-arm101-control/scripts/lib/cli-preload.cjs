'use strict'
/**
 * Node 预加载钩子：修复官方 CLI（tools/settings/cli.js、tools/teleoperation/cli.js 等）
 * 在本机 CH343 适配器上首次 discover 为空的问题（首帧丢失）。
 * 使用方式：
 *   NODE_OPTIONS="--require /path/to/so-arm101-control/scripts/lib/cli-preload.cjs" \
 *     node tools/settings/cli.js discover --port /dev/soarm101-follower
 * 不修改官方源码；只对 StsBus.prototype.discover 做重试包装。
 */
const path = require('node:path')
const { PING, sleep, resolveRepo } = require(path.join(__dirname, 'bus.cjs'))

// 修复本机 CH343"应答要等下一次写才提交"的问题：每帧后追加 1 字节空写。
try {
  if (process.env.SOARM_NO_FLUSH !== '1') {
    const { SerialTransport } = require(path.join(resolveRepo(), 'host', 'servo-driver', 'transport', 'SerialTransport.js'))
    const originalWrite = SerialTransport.prototype.write
    if (!originalWrite.__soarmFlushPatched) {
      const patchedWrite = async function writeWithFlush(data) {
        await originalWrite.call(this, data)
        const isFrame = Buffer.isBuffer(data) && data.length >= 6 && data[0] === 0xff && data[1] === 0xff
        if (!isFrame) return
        await sleep(3)
        await originalWrite.call(this, Buffer.from([0x00]))
      }
      patchedWrite.__soarmFlushPatched = true
      SerialTransport.prototype.write = patchedWrite
    }
  }
} catch (error) {
  console.error('[soarm-cli-preload] transport 补丁失败:', error.message)
}

try {
  const { StsBus } = require(path.join(resolveRepo(), 'host', 'servo-driver', 'bus', 'StsBus.js'))
  const original = StsBus.prototype.discover
  if (!original.__soarmWarmupPatched) {
    const patched = async function discoverWithWarmup(options = {}) {
      const timeoutMs = options.timeoutMs ?? 200
      const first = await original.call(this, { ...options, timeoutMs })
      if (first.ids.length) return first
      for (let i = 0; i < 3; i++) {
        try { await this.protocol.scheduler.send(PING) } catch {}
        await sleep(150)
        const retry = await original.call(this, { ...options, timeoutMs })
        if (retry.ids.length) return retry
      }
      return first
    }
    patched.__soarmWarmupPatched = true
    StsBus.prototype.discover = patched
  }
} catch (error) {
  console.error('[soarm-cli-preload] 安装失败:', error.message)
}
