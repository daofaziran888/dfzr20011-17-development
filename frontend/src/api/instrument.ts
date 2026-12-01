/** 监测仪离线读数导入 / 仪器匹配回执 / 逐瓶签收 / 时间依据补证接口封装。 */
import { request } from './client'

export interface ReceiptItem {
  行键: string
  row_key?: string
  行号?: number
  瓶号: string
  bottle_no?: string
  设备时间?: string
  device_time?: string
  设备时间原文?: string
  device_time_raw?: string
  采样点?: string
  pH值?: string
  溶解氧?: string
  浊度值?: string
  状态: string
  status?: string
  采样记录id?: number | null
  sample_id?: number | null
  时间依据id列表?: number[]
  采用时区?: string | null
  时区偏移?: string | null
  时间依据来源?: string | null
  签收人?: string | null
  确认人?: string | null
  error?: string | null
  修正记录?: unknown[]
  [key: string]: unknown
}

export interface InstrumentReceipt {
  id: number
  回执编号: string
  回执类型?: string
  import_id: number
  导入编号?: string
  文件哈希?: string
  文件名?: string
  device_id: number
  设备编号: string
  设备类型?: string
  文件设备编号?: string
  匹配结果: string
  匹配说明?: string
  status: string
  items: ReceiptItem[]
  明细?: ReceiptItem[]
  rows?: ReceiptItem[]
  签收数?: number
  入账数?: number
  开立人?: string
  开立渠道?: string
  开立时间?: string
  [key: string]: unknown
}

export interface InstrumentImportRecord {
  id: number
  导入编号: string
  文件名?: string
  文件哈希?: string
  文件设备编号?: string
  选择设备id?: number
  选择设备编号?: string
  匹配结果: string
  匹配说明?: string
  原始行数?: number
  原始行?: Record<string, unknown>[]
  原始文件内容?: string | null
  导入人?: string
  导入渠道?: string
  导入时间?: string
  回执id?: number | null
  [key: string]: unknown
}

export interface TimeEvidence {
  id: number
  证据编号?: string
  回执id?: number | null
  瓶号: string
  来源类型: string
  时区偏移: string
  采用时区: string
  凭证说明?: string
  校准请求id?: number | null
  提交人: string
  提交角色?: string
  提交渠道?: string
  提交时间?: string
  采用状态?: string
  [key: string]: unknown
}

export interface CalibrationRequest {
  id: number
  请求编号: string
  device_id: number
  设备编号: string
  校准时区: string
  时区偏移: string
  校准员: string
  提交渠道?: string
  请求时间?: string
  抵达时间?: string
  说明?: string
  [key: string]: unknown
}

export interface ActionResponse {
  ok: boolean
  message: string
  code?: string
  repeated?: boolean
  duplicate?: boolean
  matched?: boolean
  import?: InstrumentImportRecord
  导入记录?: InstrumentImportRecord
  receipt?: InstrumentReceipt
  回执?: InstrumentReceipt
  items?: ReceiptItem[]
  sample?: Record<string, unknown>
  evidence?: TimeEvidence
  时间依据?: TimeEvidence
  calibration?: CalibrationRequest
  校准请求?: CalibrationRequest
  item?: ReceiptItem
  [key: string]: unknown
}

export interface BottleTrace {
  ok: boolean
  瓶号: string
  sample?: Record<string, unknown> | null
  device?: Record<string, unknown> | null
  receipt?: InstrumentReceipt | null
  import_file?: InstrumentImportRecord | null
  evidence?: TimeEvidence[]
  时间依据?: TimeEvidence[]
  calibrations?: CalibrationRequest[]
  sibling_bottles?: Array<Record<string, unknown>>
  responsibility?: {
    采样记录负责人?: string
    签收人?: string
    确认入账人?: string
    最终责任人?: string
    依据提交人?: Array<Record<string, unknown>>
  }
  artifacts?: {
    原始导入文件存在?: boolean
    原始导入编号?: string
    文件哈希一致?: boolean
    原始行留存数?: number
    回执存在?: boolean
    回执编号?: string
    回执状态?: string
    同回执瓶号?: string[]
    B15回执留在原处?: boolean
  }
  [key: string]: unknown
}

async function post<T>(path: string, body: Record<string, unknown>): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) {
    const detail = (data as { detail?: string }).detail
    throw new Error(detail || `接口返回 ${response.status}`)
  }
  return data as T
}

async function get<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) throw new Error(`接口返回 ${response.status}`)
  return (await response.json()) as T
}

export interface ImportPayload {
  device_id?: number | null
  operator?: string
  client?: string
  role?: string
  file_name?: string
  content?: string
  rows?: Record<string, unknown>[]
  device_no?: string
}

export const instrumentApi = {
  importFile: (payload: ImportPayload) =>
    post<ActionResponse>('/api/instrument/import', payload as unknown as Record<string, unknown>),

  listReceipts: () =>
    get<{ items: InstrumentReceipt[]; total: number }>('/api/instrument/receipts?size=200'),

  listCalibrations: () =>
    get<{ items: CalibrationRequest[]; total: number }>('/api/instrument/calibration-requests'),

  sign: (receiptId: number, body: Record<string, unknown>) =>
    post<ActionResponse>(`/api/instrument/receipts/${receiptId}/sign`, body),

  confirm: (receiptId: number, body: Record<string, unknown>) =>
    post<ActionResponse>(`/api/instrument/receipts/${receiptId}/confirm`, body),

  addEvidence: (receiptId: number, body: Record<string, unknown>) =>
    post<ActionResponse>(`/api/instrument/receipts/${receiptId}/evidence`, body),

  correct: (receiptId: number, body: Record<string, unknown>) =>
    post<ActionResponse>(`/api/instrument/receipts/${receiptId}/correct`, body),

  arriveCalibration: (body: Record<string, unknown>) =>
    post<ActionResponse>('/api/instrument/calibration-requests', body),

  traceBottle: (bottle: string) =>
    get<BottleTrace>(`/api/instrument/bottles/${encodeURIComponent(bottle)}/trace`),

  getTimezoneConfig: () =>
    get<{ 默认时区?: string; 时区偏移?: string }>('/api/instrument/timezone-config'),

  updateTimezoneConfig: (offset: string, operator: string) =>
    put<{ ok: boolean; config: Record<string, unknown>; message: string }>(
      '/api/instrument/timezone-config', { offset, operator }),
}

async function put<T>(path: string, body: Record<string, unknown>): Promise<T> {
  const response = await request(path, { method: 'PUT', body: JSON.stringify(body) })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error((data as { detail?: string }).detail || `接口返回 ${response.status}`)
  return data as T
}

/** 题述 B15/B16 示例文件，供移动端「填入示例」与验收演示使用。 */
export const FIXTURE_FILE = {
  file_name: '监测仪离线读数_B15B16_20261130.json',
  device_no: 'DEVI-AQ-001',
  rows: [
    {
      瓶号: 'B15', 设备时间: '2026-11-30 09:15:00', pH值: '7.12',
      溶解氧: '6.4mg/L', 浊度值: '11.2NTU', 采样点: '淠河上游水库出口',
    },
    {
      瓶号: 'B16', 设备时间: '2026-11-30 09:22:00', pH值: '6.95',
      溶解氧: '5.8mg/L', 浊度值: '16.7NTU', 采样点: '淠河上游水库出口',
    },
  ],
}
