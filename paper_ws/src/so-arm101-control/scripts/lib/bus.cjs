'use strict'
/**
 * 稳定的 STS 总线连接助手。
 *
 * 背景：这台机器上的 CH343 适配器在串口打开后的第一帧 PING 会丢失/迟到，
 * 导致官方驱动的 discover() 首次返回空。实测"预热一帧 + 重试"后 100% 稳定。
 * 本文件只负责打开/发现/读取；不含任何运动或 EEPROM 写操作。
 */
const path = require('node:path')
const PING = Buffer.from([0xff, 0xff, 0xfe, 0x02, 0x01, 0xfe])
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

function resolveRepo() {
  if (process.env.SOARM_TOOLCHAIN) return process.env.SOARM_TOOLCHAIN
  return path.resolve(__dirname, '..', '..', '..', 'STS32XX-Firmware')
}
function loadDriver() {
  return require(path.join(resolveRepo(), 'host', 'servo-driver'))
}

/**
 * 本机 CH343 适配器存在"半双工/USB 缓冲"特性：舵机的应答要等到下一次写操作才交给主机。
 * 官方驱动是同步请求/应答模型，因此会全部超时。补丁：每次发送完整 STS 帧后追加一个
 * 1 字节空写，触发适配器把上一帧的应答提交给主机（不改官方源码，仅实例级包装）。
 */
function installFlush(servo, { flushDelayMs = 3, enabled = process.env.SOARM_NO_FLUSH !== '1' } = {}) {
  if (!enabled) return
  const transport = servo?.transport
  if (!transport || transport.__soarmFlushInstalled) return
  const originalWrite = transport.write.bind(transport)
  transport.write = async (data) => {
    await originalWrite(data)
    const isFrame = Buffer.isBuffer(data) && data.length >= 6 && data[0] === 0xff && data[1] === 0xff
    if (!isFrame) return
    await sleep(flushDelayMs)
    await originalWrite(Buffer.from([0x00]))
  }
  transport.__soarmFlushInstalled = true
}

async function openBus(port, { baudRate = 1_000_000, settleMs = 120, warmupWaitMs = 150, warmup = true } = {}) {
  const { StsServo } = loadDriver()
  const servo = new StsServo({ serial: { path: port, baudRate } })
  installFlush(servo)
  await servo.open()
  await sleep(settleMs)
  if (warmup) {
    try { await servo.protocol.scheduler.send(PING) } catch { /* 预热帧允许无应答 */ }
    await sleep(warmupWaitMs)
  }
  return servo
}

async function discoverBus(servo, { timeoutMs = 200, attempts = 4, retryDelayMs = 100, expectedCount = 6 } = {}) {
  // 广播 PING 的分槽应答偶尔会漏 1-2 个。注意：驱动的"已知 ID"集合以最后一次扫描为准，
  // 所以不能用并集（否则读寄存器会报 Unknown STS servo IDs）。这里重复扫描，直到单次
  // 结果达到 expectedCount（SO-ARM101 为 6）；否则返回最后一次结果（与内部状态一致）。
  let last = { ids: [], missingIds: [] }
  for (let i = 0; i < attempts; i++) {
    last = await servo.bus.discover({ timeoutMs })
    if (last.ids.length && last.ids.length >= expectedCount) return last
    if (i < attempts - 1) await sleep(retryDelayMs)
  }
  return last
}

async function readMotorStable(servo, id, keys, { timeoutMs = 120, attempts = 2, retryDelayMs = 40 } = {}) {
  let lastError
  for (let i = 0; i < attempts; i++) {
    try { return await servo.bus.read(id, keys, { timeoutMs }) } catch (error) { lastError = error; await sleep(retryDelayMs) }
  }
  throw lastError
}

async function connectBus(port, options = {}) {
  const servo = await openBus(port, options)
  try {
    const discovery = await discoverBus(servo, options.discovery)
    return { servo, ids: discovery.ids, discovery }
  } catch (error) {
    try { await servo.close() } catch {}
    throw error
  }
}

module.exports = { PING, sleep, resolveRepo, loadDriver, installFlush, openBus, discoverBus, readMotorStable, connectBus }
