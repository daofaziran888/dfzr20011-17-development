<template>
  <section class="ii-panel" data-testid="instrument-import-panel">
    <header class="ii-head">
      <div>
        <h3>监测仪离线读数导入 · 仪器匹配回执</h3>
        <p>
          巡护员把监测仪记录带回后，先在上方选择<strong>现场同一台仪器</strong>，再导入离线文件；
          设备编号一致才开立仪器匹配回执，随后按瓶号逐瓶签收。时间依据齐全的瓶号才能确认入账，
          已入账瓶号永久保留原始仪器时间与当时采用的时区。
        </p>
      </div>
    </header>

    <!-- 现场上下文：操作人 / 手机 / 选中仪器 -->
    <div class="ii-context">
      <label class="ii-field">
        <span>当前操作人</span>
        <input v-model="operatorName" data-testid="ii-operator" placeholder="如 张巡护 / 韩值班 / 郑校准 / 林采样" />
      </label>
      <label class="ii-field ii-field-narrow">
        <span>手机标识（两部手机分别补证时区分）</span>
        <input v-model="phoneId" data-testid="ii-phone" placeholder="如 phone-cal-01" />
      </label>
      <label class="ii-field ii-field-device">
        <span>现场选中的仪器（必须与文件设备编号相同）</span>
        <select v-model="selectedDeviceId" data-testid="ii-device-select">
          <option :value="null">请选择现场仪器…</option>
          <option v-for="d in devices" :key="String(d.id)" :value="Number(d.id)"
                  :data-testid="`ii-device-option-${d.id}`">
            {{ d['设备编号'] }}｜{{ d['设备类型'] }}｜{{ d['安装位置'] }}
          </option>
        </select>
      </label>
    </div>

    <div class="ii-import-bar">
      <input ref="fileInputRef" type="file" accept=".json,.csv,.txt,application/json,text/csv"
             data-testid="ii-file-input" @change="onFilePicked" />
      <button class="btn ghost" type="button" data-testid="ii-load-fixture" @click="loadFixture">
        填入 B15/B16 示例文件
      </button>
      <button class="btn primary" type="button" data-testid="ii-import-submit" :disabled="busy" @click="doImport">
        {{ busy ? '处理中…' : '导入并匹配回执' }}
      </button>
    </div>
    <textarea v-model="fileContent" class="ii-content" rows="6" data-testid="ii-content"
              placeholder="粘贴监测仪离线文件内容（JSON 含 device_no/rows，或 CSV：瓶号,设备时间,pH值,…）"></textarea>
    <input v-model="fileName" class="ii-filename" data-testid="ii-filename" placeholder="文件名（可选）" />

    <p v-if="notice" class="ii-notice" data-testid="ii-notice">{{ notice }}</p>
    <p v-if="error" class="ii-error" data-testid="ii-error">{{ error }}</p>

    <!-- 最近一次导入的匹配结论 -->
    <div v-if="lastResult" class="ii-match-banner"
         :class="lastResult.matched ? 'ok' : 'bad'" data-testid="ii-match-banner">
      <template v-if="lastResult.matched">
        ✅ 仪器匹配成功：回执
        <strong>{{ lastResult.receipt?.['回执编号'] }}</strong>
        ，共 {{ lastResult.items?.length ?? lastResult.receipt?.items?.length ?? 0 }} 个瓶号
        <span v-if="lastResult.repeated">（同一文件重复选中，复用原回执，每行最多入账一次）</span>
      </template>
      <template v-else>
        ⛔ 设备不匹配：{{ lastResult.message }}
        <strong>本次未向任何瓶号写入读数。</strong>
      </template>
    </div>

    <!-- 时区配置（仅默认提示；不改写已入账快照） -->
    <details class="ii-config">
      <summary>时区默认配置（改配置不影响已确认瓶号的时区快照）</summary>
      <div class="ii-inline">
        <select v-model="configOffset" data-testid="ii-config-offset">
          <option value="+08:00">UTC+8</option>
          <option value="+07:00">UTC+7</option>
          <option value="+00:00">UTC+0</option>
        </select>
        <button class="btn" type="button" data-testid="ii-config-save" @click="saveConfig">保存默认时区</button>
        <span class="ii-muted">当前配置：{{ configLabel }}</span>
      </div>
    </details>

    <!-- 回执列表（逐瓶核对） -->
    <div v-for="rcp in receipts" :key="String(rcp.id)" class="ii-receipt"
         :data-testid="`receipt-card-${rcp.id}`" :data-status="rcp.status">
      <header class="ii-receipt-head">
        <div>
          <strong data-testid="ii-receipt-no">{{ rcp['回执编号'] }}</strong>
          <span class="ii-chip">{{ rcp['匹配结果'] }}</span>
          <span class="ii-chip">{{ rcp.status }}</span>
        </div>
        <div class="ii-receipt-meta">
          <span>文件设备：{{ rcp['文件设备编号'] || '—' }}</span>
          <span>现场仪器：{{ rcp['设备编号'] }}</span>
          <span>开立：{{ rcp['开立人'] }} · {{ rcp['开立时间'] }}</span>
          <button class="link" type="button" :data-testid="`trace-receipt-${rcp.id}`"
                  @click="traceBottle(rcp.items?.[0]?.['瓶号'] || 'B16', 'bar')">追溯本回执</button>
        </div>
      </header>

      <div v-for="item in rcp.items" :key="item['行键']" class="ii-bottle"
           :data-testid="`bottle-${item['瓶号']}`" :data-status="item['状态']">
        <div class="ii-bottle-head">
          <div class="ii-bottle-title">
            <b>瓶号 {{ item['瓶号'] || '（缺瓶号）' }}</b>
            <span class="ii-state" :class="stateClass(item['状态'])" data-testid="ii-bottle-state">
              {{ item['状态'] }}
            </span>
          </div>
          <div class="ii-readings">
            <span>设备时间：<code>{{ item['设备时间原文'] || item['设备时间'] || '—' }}</code></span>
            <span>pH：{{ item['pH值'] || '—' }}</span>
            <span>溶解氧：{{ item['溶解氧'] || '—' }}</span>
            <span>浊度：{{ item['浊度值'] || '—' }}</span>
            <span v-if="item['采样点']">采样点：{{ item['采样点'] }}</span>
          </div>
          <div v-if="item['采样记录id']" class="ii-sample-link" data-testid="ii-sample-link">
            采样记录 #{{ item['采样记录id'] }}
            <template v-if="sampleOf(item)">
              ｜状态 {{ sampleOf(item)?.['status'] }}
              ｜负责人 {{ sampleOf(item)?.['负责人'] ?? '—' }}
              <template v-if="sampleOf(item)?.['采用时区']">
                ｜入账时区 {{ sampleOf(item)?.['采用时区'] }}
              </template>
            </template>
          </div>
          <p v-if="item['error'] && item['状态'] !== '已入账'" class="ii-row-error">{{ item['error'] }}</p>
        </div>

        <!-- 已提交的时间依据（两条通道留痕） -->
        <ul v-if="evidenceOf(rcp, item).length" class="ii-evidence-list" data-testid="ii-evidence-list">
          <li v-for="ev in evidenceOf(rcp, item)" :key="String(ev.id)" :data-testid="`evidence-${ev.id}`">
            <span class="ii-chip" :class="ev['来源类型'] === '设备校准' ? 'chip-cal' : 'chip-label'">
              {{ ev['来源类型'] }}
            </span>
            <strong>{{ ev['采用时区'] }}</strong>
            <span>{{ ev['提交人'] }}（{{ ev['提交角色'] || '—' }}）</span>
            <span>手机 {{ ev['提交渠道'] }}</span>
            <span>{{ ev['提交时间'] }}</span>
            <em v-if="ev['采用状态'] === '已采用'" class="ii-adopted">已采用</em>
          </li>
        </ul>

        <div class="ii-row-actions">
          <button class="btn" type="button" :data-testid="`sign-${item['瓶号']}`"
                  :disabled="busy || Boolean(item['采样记录id'])"
                  @click="doSign(rcp, item)">
            {{ item['采样记录id'] ? `已签收 #${item['采样记录id']}` : '逐瓶签收' }}
          </button>
          <button class="btn primary" type="button" :data-testid="`confirm-${item['瓶号']}`"
                  :disabled="busy || item['状态'] === '已入账'"
                  @click="doConfirm(rcp, item)">
            {{ item['状态'] === '已入账' ? '已确认入账' : '确认入账' }}
          </button>
          <button class="btn ghost" type="button" :data-testid="`trace-${item['瓶号']}`"
                  @click="traceBottle(item['瓶号'], 'row')">追溯 {{ item['瓶号'] }}</button>
        </div>

        <!-- 时间依据补证（瓶签 / 校准，两部手机分别提交） -->
        <details class="ii-sub" :open="openEvidenceKey === formKey(rcp, item)"
                 @toggle="onEvidenceToggle($event, rcp, item)">
          <summary data-testid="ii-evidence-toggle">补时间依据（现场瓶签 / 设备校准）</summary>
          <div class="ii-form-grid">
            <label class="ii-field">
              <span>依据来源</span>
              <select v-model="evForm(formKey(rcp, item)).source" :data-testid="`ev-source-${item['瓶号']}`">
                <option value="现场瓶签">现场原瓶签（证明 UTC+8）</option>
                <option value="设备校准">迟到的设备校准（UTC+7）</option>
              </select>
            </label>
            <label class="ii-field ii-field-narrow">
              <span>时区</span>
              <select v-model="evForm(formKey(rcp, item)).offset" :data-testid="`ev-offset-${item['瓶号']}`">
                <option value="+08:00">UTC+8（+08:00）</option>
                <option value="+07:00">UTC+7（+07:00）</option>
                <option value="+00:00">UTC+0（+00:00）</option>
              </select>
            </label>
            <label class="ii-field ii-field-grow">
              <span>凭证说明（瓶签内容 / 校准单号）</span>
              <input v-model="evForm(formKey(rcp, item)).credential"
                     :data-testid="`ev-credential-${item['瓶号']}`"
                     placeholder="如：B16 原瓶签载明北京时间；或校准单 CAL-LATE-07" />
            </label>
            <button class="btn" type="button" :data-testid="`ev-submit-${item['瓶号']}`"
                    :disabled="busy" @click="doEvidence(rcp, item)">
              以当前手机提交依据
            </button>
          </div>
        </details>

        <!-- 失败行单独修正 -->
        <details class="ii-sub">
          <summary data-testid="ii-correct-toggle">该行有误？单独修正后重送（不影响其他行/原件）</summary>
          <div class="ii-form-grid">
            <label class="ii-field"><span>设备时间</span>
              <input v-model="correctForm(formKey(rcp, item), item).设备时间"
                     :data-testid="`corr-time-${item['瓶号']}`" /></label>
            <label class="ii-field ii-field-narrow"><span>pH值</span>
              <input v-model="correctForm(formKey(rcp, item), item).pH值"
                     :data-testid="`corr-ph-${item['瓶号']}`" /></label>
            <label class="ii-field ii-field-narrow"><span>溶解氧</span>
              <input v-model="correctForm(formKey(rcp, item), item).溶解氧"
                     :data-testid="`corr-do-${item['瓶号']}`" /></label>
            <label class="ii-field ii-field-narrow"><span>浊度值</span>
              <input v-model="correctForm(formKey(rcp, item), item).浊度值"
                     :data-testid="`corr-turb-${item['瓶号']}`" /></label>
            <label class="ii-field ii-field-grow"><span>修正原因</span>
              <input v-model="correctForm(formKey(rcp, item), item).reason"
                     :data-testid="`corr-reason-${item['瓶号']}`" placeholder="如：导出缺值，现场复核补录" /></label>
            <button class="btn" type="button" :data-testid="`corr-submit-${item['瓶号']}`"
                    :disabled="busy || item['状态'] === '已入账'"
                    @click="doCorrect(rcp, item)">修正该行并重送</button>
          </div>
        </details>

        <!-- 单瓶追溯结果 -->
        <div v-if="traceData && traceSource === 'row' && tracedBottle === item['瓶号']"
             class="ii-trace" data-testid="trace-result">
          <TraceChain :trace="traceData" />
        </div>
      </div>
    </div>

    <p v-if="!receipts.length" class="ii-muted ii-empty-receipt" data-testid="ii-no-receipt">
      暂无仪器匹配回执：选择仪器并导入文件后，回执与逐瓶明细会显示在这里。
    </p>

    <!-- 设备校准请求抵达 -->
    <section class="ii-cal" data-testid="ii-calibration">
      <h4>设备校准请求抵达（迟到的 UTC+7 校准）</h4>
      <div class="ii-form-grid">
        <label class="ii-field">
          <span>校准设备</span>
          <select v-model="calDeviceId" data-testid="ii-cal-device">
            <option :value="null">选择设备…</option>
            <option v-for="d in devices" :key="`cal-${String(d.id)}`" :value="Number(d.id)">
              {{ d['设备编号'] }}｜{{ d['设备类型'] }}
            </option>
          </select>
        </label>
        <label class="ii-field ii-field-narrow">
          <span>校准时区</span>
          <select v-model="calOffset" data-testid="ii-cal-offset">
            <option value="+07:00">UTC+7</option>
            <option value="+08:00">UTC+8</option>
            <option value="+00:00">UTC+0</option>
          </select>
        </label>
        <label class="ii-field ii-field-narrow">
          <span>校准员</span>
          <input v-model="calOfficer" data-testid="ii-cal-officer" placeholder="郑校准" />
        </label>
        <label class="ii-field ii-field-grow">
          <span>说明 / 校准单号</span>
          <input v-model="calNote" data-testid="ii-cal-note" placeholder="如：CAL-LATE-07，第一瓶确认后送达" />
        </label>
        <button class="btn primary" type="button" data-testid="ii-cal-submit" :disabled="busy"
                @click="doArriveCalibration">校准请求抵达</button>
      </div>
      <ul v-if="calibrations.length" class="ii-cal-list" data-testid="ii-cal-list">
        <li v-for="c in calibrations" :key="String(c.id)" :data-testid="`cal-${c.id}`">
          <code>{{ c['请求编号'] }}</code> {{ c['设备编号'] }} 校准基准
          <strong>{{ c['校准时区'] }}</strong> · {{ c['校准员'] }} · 手机 {{ c['提交渠道'] }} · {{ c['抵达时间'] }}
        </li>
      </ul>
    </section>

    <!-- 全局追溯查询 -->
    <section class="ii-trace-bar" data-testid="ii-trace-bar">
      <h4>查采样记录与设备关联，接回原导入</h4>
      <div class="ii-inline">
        <input v-model="traceBottleInput" data-testid="ii-trace-input" placeholder="输入瓶号，如 B16"
               @keyup.enter="traceBottle(traceBottleInput)" />
        <button class="btn primary" type="button" data-testid="ii-trace-query" @click="traceBottle(traceBottleInput)">
          追溯责任链
        </button>
      </div>
      <div v-if="traceData && traceSource === 'bar'" class="ii-trace ii-trace-global">
        <TraceChain :trace="traceData" />
      </div>
    </section>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { listEntries } from '@/api/backend-service'
import { request } from '@/api/client'
import {
  FIXTURE_FILE,
  instrumentApi,
  type ActionResponse,
  type BottleTrace,
  type CalibrationRequest,
  type InstrumentReceipt,
  type ReceiptItem,
  type TimeEvidence,
} from '@/api/instrument'
import type { EntryRow } from '@/data/types'
import TraceChain from './TraceChain.vue'

const emit = defineEmits<{ (e: 'refresh'): void }>()

const devices = ref<EntryRow[]>([])
const selectedDeviceId = ref<number | null>(null)
const operatorName = ref('张巡护')
const phoneId = ref('phone-ranger-01')

const fileInputRef = ref<HTMLInputElement | null>(null)
const fileName = ref('')
const fileContent = ref('')
const busy = ref(false)
const notice = ref('')
const error = ref('')
const lastResult = ref<ActionResponse | null>(null)

const receipts = ref<InstrumentReceipt[]>([])
const calibrations = ref<CalibrationRequest[]>([])

const configOffset = ref('+08:00')
const configLabel = ref('UTC+8')

interface EvFormState {
  source: string
  offset: string
  credential: string
}
const evForms = reactive<Record<string, EvFormState>>({})
function formKey(rcp: InstrumentReceipt, item: ReceiptItem): string {
  return `${rcp.id}:${String(item['行键'])}`
}
function evForm(key: string): EvFormState {
  if (!evForms[key]) evForms[key] = { source: '现场瓶签', offset: '+08:00', credential: '' }
  return evForms[key]
}

interface CorrectFormState {
  设备时间: string
  pH值: string
  溶解氧: string
  浊度值: string
  reason: string
}
const correctForms = reactive<Record<string, CorrectFormState>>({})
function correctForm(key: string, item?: ReceiptItem): CorrectFormState {
  if (!correctForms[key]) {
    correctForms[key] = {
      设备时间: item ? String(item['设备时间原文'] ?? item['设备时间'] ?? '') : '',
      pH值: item ? String(item['pH值'] ?? '') : '',
      溶解氧: item ? String(item['溶解氧'] ?? '') : '',
      浊度值: item ? String(item['浊度值'] ?? '') : '',
      reason: '',
    }
  }
  return correctForms[key]
}

const openEvidenceKey = ref<string | null>(null)
function onEvidenceToggle(event: Event, rcp: InstrumentReceipt, item: ReceiptItem) {
  const details = event.target as HTMLDetailsElement
  openEvidenceKey.value = details.open ? formKey(rcp, item) : null
}

const calDeviceId = ref<number | null>(null)
const calOffset = ref('+07:00')
const calOfficer = ref('郑校准')
const calNote = ref('CAL-LATE-07：值班员确认 B15 后送达的迟到 UTC+7 校准')

const traceBottleInput = ref('B16')
const tracedBottle = ref<string | null>(null)
const traceSource = ref<'row' | 'bar'>('bar')
const traceData = ref<BottleTrace | null>(null)

const sampleCache = computed(() => {
  const map = new Map<number, Record<string, unknown>>()
  for (const rcp of receipts.value) {
    for (const item of rcp.items) {
      const sid = item['采样记录id'] ?? item['sample_id']
      if (typeof sid === 'number') {
        // 采样记录详情通过追溯/列表接口获取；这里用回执内联信息占位，
        // 真实字段在 TraceChain 与刷新后的工作台表格中可见。
        map.set(sid, { status: item['状态'] === '已入账' ? '已确认' : '待确认',
          负责人: item['确认人'] ?? item['签收人'], 采用时区: item['采用时区'] })
      }
    }
  }
  return map
})
function sampleOf(item: ReceiptItem): Record<string, unknown> | undefined {
  const sid = item['采样记录id'] ?? item['sample_id']
  return typeof sid === 'number' ? sampleCache.value.get(sid) : undefined
}

const evidenceMap = ref<TimeEvidence[]>([])

function evidenceOf(rcp: InstrumentReceipt, item: ReceiptItem): TimeEvidence[] {
  const fromMap = evidenceMap.value.filter(
    (e) => Number(e['回执id']) === rcp.id && e['瓶号'] === item['瓶号'],
  )
  const fromTrace = (traceData.value?.evidence ?? []).filter((e) => e['瓶号'] === item['瓶号'])
  const merged = [...fromMap]
  for (const e of fromTrace) {
    if (!merged.some((m) => m.id === e.id)) merged.push(e)
  }
  return merged.sort((a, b) => Number(a.id) - Number(b.id))
}

function stateClass(status: string): string {
  if (status === '已入账') return 'st-accounted'
  if (status === '待补证' || status === '失败' || status === '设备不匹配') return 'st-blocked'
  if (status === '待入账' || status === '已签收') return 'st-ready'
  return 'st-wait'
}

function setNotice(msg: string) {
  notice.value = msg
  error.value = ''
}
function setError(msg: string) {
  error.value = msg
  notice.value = ''
}

async function loadDevices() {
  try {
    const page = await listEntries('device', { size: '200' })
    devices.value = page.items
    const aq = page.items.find((d) => d['设备编号'] === 'DEVI-AQ-001')
    if (aq && selectedDeviceId.value === null) selectedDeviceId.value = Number(aq.id)
    if (aq && calDeviceId.value === null) calDeviceId.value = Number(aq.id)
  } catch (e) {
    setError(e instanceof Error ? e.message : '设备列表读取失败')
  }
}

async function loadReceipts() {
  try {
    const [rcpPage, evRes] = await Promise.all([
      instrumentApi.listReceipts(),
      instrumentApi.listCalibrations().catch(() => ({ items: [] as CalibrationRequest[], total: 0 })),
    ])
    receipts.value = rcpPage.items
    calibrations.value = evRes.items
    // 证据实体：通用 time_evidence 列表包含每条补证的来源/时区/提交手机/采用状态
    try {
      const response = await request('/api/time_evidence?size=200')
      if (response.ok) {
        const page = (await response.json()) as { items: TimeEvidence[] }
        evidenceMap.value = page.items ?? []
      }
    } catch {
      evidenceMap.value = []
    }
  } catch (e) {
    setError(e instanceof Error ? e.message : '回执列表读取失败')
  }
}

function onFilePicked(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  fileName.value = file.name
  file.text().then((text) => {
    fileContent.value = text
    setNotice(`已读取文件 ${file.name}（${text.length} 字符），确认现场仪器后点击导入`)
  }).catch(() => setError('文件读取失败'))
}

function loadFixture() {
  fileContent.value = JSON.stringify(FIXTURE_FILE, null, 2)
  fileName.value = FIXTURE_FILE.file_name
  const aq = devices.value.find((d) => d['设备编号'] === 'DEVI-AQ-001')
  if (aq) selectedDeviceId.value = Number(aq.id)
  setNotice('已填入 B15/B16 示例文件（设备 DEVI-AQ-001），请确认现场选中仪器一致后导入')
}

async function doImport() {
  if (selectedDeviceId.value === null) {
    setError('请先选择现场选中的仪器；设备编号不一致时不能把数字写给任何瓶号')
    return
  }
  if (!fileContent.value.trim()) {
    setError('请先选择/粘贴仪器离线文件内容，或点击「填入 B15/B16 示例文件」')
    return
  }
  busy.value = true
  try {
    const res = await instrumentApi.importFile({
      device_id: selectedDeviceId.value,
      operator: operatorName.value || '巡护员',
      client: phoneId.value || 'mobile',
      role: '巡护员',
      file_name: fileName.value || 'instrument-readings',
      content: fileContent.value,
    })
    lastResult.value = res
    if (res.ok) {
      setNotice(res.message)
      await loadReceipts()
      emit('refresh')
    } else {
      setError(res.message)
      await loadReceipts()
    }
  } catch (e) {
    setError(e instanceof Error ? e.message : '导入失败')
  } finally {
    busy.value = false
  }
}

function contextBody(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return { operator: operatorName.value || '巡护员', client: phoneId.value || 'mobile', ...extra }
}

async function doSign(rcp: InstrumentReceipt, item: ReceiptItem) {
  busy.value = true
  try {
    const res = await instrumentApi.sign(rcp.id, contextBody({ bottle_no: item['瓶号'] }))
    if (!res.ok) throw new Error(res.message)
    setNotice(res.message)
    await loadReceipts()
    emit('refresh')
  } catch (e) {
    setError(e instanceof Error ? e.message : '签收失败')
  } finally {
    busy.value = false
  }
}

async function doEvidence(rcp: InstrumentReceipt, item: ReceiptItem) {
  const form = evForm(formKey(rcp, item))
  busy.value = true
  try {
    const res = await instrumentApi.addEvidence(rcp.id, contextBody({
      bottle_no: item['瓶号'],
      source: form.source,
      offset: form.offset,
      credential: form.credential || undefined,
    }))
    if (!res.ok) throw new Error(res.message)
    setNotice(res.message)
    form.credential = ''
    await loadReceipts()
  } catch (e) {
    setError(e instanceof Error ? e.message : '时间依据提交失败')
  } finally {
    busy.value = false
  }
}

async function doConfirm(rcp: InstrumentReceipt, item: ReceiptItem) {
  busy.value = true
  try {
    const hasEvidence = (item['时间依据id列表']?.length ?? 0) > 0 || evidenceOf(rcp, item).length > 0
    const form = evForm(formKey(rcp, item))
    const body = contextBody({ bottle_no: item['瓶号'] })
    if (!hasEvidence) {
      // 尚无任何补证时，用当前依据表单（默认现场瓶签 UTC+8）随确认一起提交，
      // 对应 B15 瓶签可独立证明时区的场景。
      body.source = form.source
      body.offset = form.offset
      if (form.credential) body.credential = form.credential
    }
    const res = await instrumentApi.confirm(rcp.id, body)
    if (!res.ok) {
      setError(res.message)
      openEvidenceKey.value = formKey(rcp, item)
      return
    }
    setNotice(res.message)
    await loadReceipts()
    emit('refresh')
    if (tracedBottle.value === item['瓶号']) await traceBottle(item['瓶号'], 'row')
  } catch (e) {
    setError(e instanceof Error ? e.message : '确认入账失败')
  } finally {
    busy.value = false
  }
}

async function doCorrect(rcp: InstrumentReceipt, item: ReceiptItem) {
  const form = correctForm(formKey(rcp, item))
  busy.value = true
  try {
    const corrections: Record<string, string> = {}
    for (const field of ['设备时间', 'pH值', '溶解氧', '浊度值'] as const) {
      if (form[field].trim() !== '') corrections[field] = form[field].trim()
    }
    const res = await instrumentApi.correct(rcp.id, contextBody({
      bottle_no: item['瓶号'],
      corrections,
      reason: form.reason || '失败行单独修正后再送',
    }))
    if (!res.ok) throw new Error(res.message)
    setNotice(res.message)
    await loadReceipts()
    emit('refresh')
  } catch (e) {
    setError(e instanceof Error ? e.message : '行修正失败')
  } finally {
    busy.value = false
  }
}

async function doArriveCalibration() {
  if (calDeviceId.value === null) {
    setError('请选择校准对应的设备')
    return
  }
  busy.value = true
  try {
    const res = await instrumentApi.arriveCalibration({
      device_id: calDeviceId.value,
      offset: calOffset.value,
      operator: calOfficer.value || operatorName.value || '校准员',
      role: '校准员',
      client: phoneId.value || 'calibrator-phone',
      note: calNote.value || undefined,
    })
    if (!res.ok) throw new Error(res.message)
    setNotice(res.message)
    await loadReceipts()
  } catch (e) {
    setError(e instanceof Error ? e.message : '校准请求送达失败')
  } finally {
    busy.value = false
  }
}

async function saveConfig() {
  try {
    const res = await instrumentApi.updateTimezoneConfig(configOffset.value, operatorName.value)
    if (!res.ok) throw new Error(res.message)
    configLabel.value = configOffset.value === '+08:00' ? 'UTC+8'
      : configOffset.value === '+07:00' ? 'UTC+7' : 'UTC+0'
    setNotice(res.message)
  } catch (e) {
    setError(e instanceof Error ? e.message : '配置保存失败')
  }
}

async function traceBottle(bottle: string, source: 'row' | 'bar' = 'bar') {
  const key = (bottle || '').trim()
  if (!key) {
    setError('请输入要追溯的瓶号')
    return
  }
  traceBottleInput.value = key
  tracedBottle.value = key
  traceSource.value = source
  try {
    traceData.value = await instrumentApi.traceBottle(key)
  } catch (e) {
    traceData.value = null
    setError(e instanceof Error ? e.message : '追溯失败')
  }
}

onMounted(async () => {
  await Promise.all([loadDevices(), loadReceipts()])
  try {
    const cfg = await instrumentApi.getTimezoneConfig()
    if (cfg['时区偏移']) {
      configOffset.value = cfg['时区偏移']
      configLabel.value = cfg['默认时区'] || cfg['时区偏移']
    }
  } catch {
    // 配置读取失败不阻塞主流程
  }
})
</script>

<style scoped>
.ii-panel {
  background: #fff;
  border: 1px solid var(--border, #cfdbd5);
  border-radius: 12px;
  padding: 16px;
  margin: 16px 0;
}
.ii-head h3 { margin: 0 0 6px; font-size: 18px; color: #163e32; }
.ii-head p { margin: 0 0 12px; font-size: 13px; color: var(--muted, #50665e); line-height: 1.7; }
.ii-context, .ii-import-bar, .ii-form-grid, .ii-inline {
  display: flex; flex-wrap: wrap; gap: 10px; align-items: flex-end;
}
.ii-context { margin-bottom: 10px; }
.ii-field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted, #50665e); flex: 1 1 180px; min-width: 160px; }
.ii-field-narrow { flex: 0 1 150px; min-width: 130px; }
.ii-field-device { flex: 2 1 260px; }
.ii-field-grow { flex: 2 1 220px; }
.ii-field input, .ii-field select, .ii-content, .ii-filename, .ii-inline input, .ii-inline select {
  font: inherit; font-size: 13px; padding: 8px 10px; border: 1px solid #9eafa4; border-radius: 6px; background: #fff; color: #192e27;
}
.ii-content { width: 100%; margin-top: 10px; resize: vertical; font-family: ui-monospace, Menlo, monospace; font-size: 12px; }
.ii-filename { width: 100%; margin-top: 8px; }
.ii-import-bar { margin-top: 10px; }
.ii-import-bar input[type='file'] { font-size: 13px; flex: 1 1 220px; }
.ii-notice { color: #175849; background: #e6f4ec; border: 1px solid #bfe3cf; padding: 8px 12px; border-radius: 8px; font-size: 13px; margin: 10px 0 0; }
.ii-error { color: #b42318; background: #fdeceb; border: 1px solid #f3c2bd; padding: 8px 12px; border-radius: 8px; font-size: 13px; margin: 10px 0 0; }
.ii-match-banner { margin-top: 10px; padding: 10px 12px; border-radius: 8px; font-size: 13px; line-height: 1.7; }
.ii-match-banner.ok { background: #e6f4ec; border: 1px solid #bfe3cf; color: #14532d; }
.ii-match-banner.bad { background: #fdeceb; border: 1px solid #f3c2bd; color: #991b1b; }
.ii-config { margin-top: 12px; border-top: 1px dashed var(--border, #cfdbd5); padding-top: 10px; font-size: 13px; }
.ii-config summary, .ii-sub summary { cursor: pointer; color: #175849; font-weight: 600; padding: 6px 0; }
.ii-muted { color: var(--muted, #50665e); font-size: 12px; }
.ii-empty-receipt { padding: 14px; text-align: center; border: 1px dashed var(--border, #cfdbd5); border-radius: 8px; }
.ii-receipt { border: 1px solid var(--border, #cfdbd5); border-radius: 10px; padding: 12px; margin-top: 14px; background: #fbfdfb; }
.ii-receipt-head { display: flex; justify-content: space-between; gap: 10px; flex-wrap: wrap; border-bottom: 1px solid var(--border, #cfdbd5); padding-bottom: 8px; margin-bottom: 10px; }
.ii-receipt-head strong { font-size: 15px; color: #163e32; margin-right: 8px; }
.ii-receipt-meta { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; font-size: 12px; color: var(--muted, #50665e); }
.ii-chip { display: inline-block; background: #e6ede7; color: #344e40; border-radius: 999px; padding: 2px 10px; font-size: 12px; margin-right: 6px; }
.ii-chip.chip-cal { background: #e3edff; color: #1d4ed8; }
.ii-chip.chip-label { background: #e6f4ec; color: #175849; }
.ii-bottle { border: 1px solid #dde7e0; border-radius: 8px; padding: 10px 12px; margin-top: 10px; background: #fff; }
.ii-bottle[data-status='已入账'] { border-color: #bfe3cf; background: #f7fcf9; }
.ii-bottle[data-status='待补证'], .ii-bottle[data-status='失败'], .ii-bottle[data-status='设备不匹配'] { border-color: #f3c2bd; background: #fff8f7; }
.ii-bottle-head { display: flex; flex-direction: column; gap: 6px; }
.ii-bottle-title { display: flex; align-items: center; gap: 10px; }
.ii-bottle-title b { font-size: 15px; }
.ii-state { font-size: 12px; border-radius: 999px; padding: 2px 10px; background: #eef2f0; color: #50665e; }
.ii-state.st-accounted { background: #dcfce7; color: #166534; }
.ii-state.st-blocked { background: #fee2e2; color: #991b1b; }
.ii-state.st-ready { background: #fef9c3; color: #854d0e; }
.ii-readings { display: flex; flex-wrap: wrap; gap: 12px; font-size: 13px; color: #334155; }
.ii-readings code { background: #f1f5f9; padding: 1px 6px; border-radius: 4px; }
.ii-sample-link { font-size: 12px; color: #175849; }
.ii-row-error { margin: 4px 0 0; font-size: 12px; color: #b42318; }
.ii-evidence-list { list-style: none; margin: 8px 0 0; padding: 0; display: flex; flex-direction: column; gap: 6px; }
.ii-evidence-list li { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; font-size: 12px; background: #f6f9f7; border: 1px solid #e2ebe5; border-radius: 6px; padding: 6px 10px; }
.ii-adopted { font-style: normal; background: #175849; color: #fff; border-radius: 999px; padding: 1px 8px; font-size: 11px; }
.ii-row-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.ii-sub { margin-top: 8px; border-top: 1px dashed #e2ebe5; padding-top: 4px; }
.ii-form-grid { margin-top: 8px; align-items: flex-end; }
.ii-trace { margin-top: 10px; }
.ii-cal, .ii-trace-bar { margin-top: 16px; border-top: 2px solid #e6ede7; padding-top: 12px; }
.ii-cal h4, .ii-trace-bar h4 { margin: 0 0 10px; font-size: 15px; color: #163e32; }
.ii-cal-list { list-style: none; margin: 10px 0 0; padding: 0; display: flex; flex-direction: column; gap: 6px; font-size: 13px; }
.ii-cal-list li { background: #f6f9f7; border: 1px solid #e2ebe5; border-radius: 6px; padding: 6px 10px; }
.ii-trace-bar .ii-inline input { min-width: 220px; flex: 1; }
.ii-trace-global { border: 1px solid var(--border, #cfdbd5); border-radius: 8px; padding: 10px; background: #fbfdfb; }
@media (max-width: 720px) {
  .ii-panel { padding: 12px; }
  .ii-field, .ii-field-narrow, .ii-field-device, .ii-field-grow { flex-basis: 100%; }
  .ii-receipt-meta { gap: 6px 12px; }
}
</style>
