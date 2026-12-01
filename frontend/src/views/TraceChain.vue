<template>
  <div v-if="trace" class="tc-wrap" data-testid="trace-chain">
    <div class="tc-title">
      <strong>瓶号 {{ trace['瓶号'] }} 责任链</strong>
      <span class="tc-ok" :class="trace.ok ? 'is-ok' : 'is-bad'">{{ trace.ok ? '链路完整' : '链路不完整' }}</span>
    </div>

    <dl class="tc-grid">
      <dt>原始导入文件</dt>
      <dd>
        <template v-if="trace.import_file">
          {{ trace.import_file['导入编号'] }}（{{ trace.import_file['文件名'] }}）
          ｜哈希 {{ shortHash(trace.import_file['文件哈希'] as string) }}
          ｜文件设备 {{ trace.import_file['文件设备编号'] }}
          ｜{{ trace.import_file['匹配结果'] }}
        </template>
        <span v-else class="tc-missing">未找到原始导入</span>
      </dd>

      <dt>仪器匹配回执</dt>
      <dd>
        <template v-if="trace.receipt">
          {{ trace.receipt['回执编号'] }} ｜ {{ trace.receipt['设备编号'] }} ｜ 状态 {{ trace.receipt.status }}
        </template>
        <span v-else class="tc-missing">无回执</span>
      </dd>

      <dt>监测设备</dt>
      <dd>
        <template v-if="trace.device">
          {{ trace.device['设备编号'] }}（{{ trace.device['设备类型'] }}，{{ trace.device['安装位置'] }}）
        </template>
        <span v-else class="tc-missing">未关联设备</span>
      </dd>

      <dt>采样记录</dt>
      <dd>
        <template v-if="trace.sample">
          #{{ trace.sample['id'] }} ｜状态 {{ trace.sample['status'] }}
          ｜负责人 {{ trace.sample['负责人'] ?? '—' }}
          <br />
          原始仪器时间：<code>{{ trace.sample['原始仪器时间'] ?? '—' }}</code>
          ｜当时采用时区：<strong>{{ trace.sample['采用时区'] ?? '未入账' }}</strong>
          （偏移 {{ trace.sample['时区偏移'] ?? '—' }}）
          ｜依据：{{ trace.sample['时间依据来源'] ?? '—' }}
        </template>
        <span v-else class="tc-missing">尚无采样记录（可能仍在待核）</span>
      </dd>

      <dt>时间依据（两部手机）</dt>
      <dd>
        <ul v-if="trace.evidence && trace.evidence.length" class="tc-ev">
          <li v-for="ev in trace.evidence" :key="ev.id">
            <span class="tc-chip" :class="ev['来源类型'] === '设备校准' ? 'chip-cal' : 'chip-label'">
              {{ ev['来源类型'] }}
            </span>
            {{ ev['采用时区'] }} ｜ {{ ev['提交人'] }}（{{ ev['提交角色'] }}）
            ｜手机 {{ ev['提交渠道'] }} ｜ {{ ev['提交时间'] }}
            <em v-if="ev['采用状态'] === '已采用'" class="tc-adopted">已采用</em>
          </li>
        </ul>
        <span v-else class="tc-missing">暂无时间依据</span>
      </dd>

      <dt>设备校准请求</dt>
      <dd>
        <ul v-if="trace.calibrations && trace.calibrations.length" class="tc-ev">
          <li v-for="c in trace.calibrations" :key="String(c.id)">
            <code>{{ c['请求编号'] }}</code> {{ c['设备编号'] }} 基准 {{ c['校准时区'] }}
            ｜{{ c['校准员'] }} ｜{{ c['抵达时间'] }}
          </li>
        </ul>
        <span v-else>无校准请求</span>
      </dd>

      <dt>责任认定</dt>
      <dd>
        最终负责人：<strong data-testid="trace-responsible">{{ trace.responsibility?.['最终责任人'] ?? '—' }}</strong>
        ｜签收人 {{ trace.responsibility?.['签收人'] ?? '—' }}
        ｜确认人 {{ trace.responsibility?.['确认入账人'] ?? '—' }}
      </dd>

      <dt>原件与回执留存</dt>
      <dd>
        <ul class="tc-art">
          <li :class="trace.artifacts?.['原始导入文件存在'] ? 'ok' : 'bad'">
            原始文件存在：{{ trace.artifacts?.['原始导入编号'] ?? '—' }}（{{ trace.artifacts?.['原始行留存数'] ?? 0 }} 行）
          </li>
          <li :class="trace.artifacts?.['文件哈希一致'] ? 'ok' : 'bad'">文件哈希与回执一致</li>
          <li :class="trace.artifacts?.['B15回执留在原处'] ? 'ok' : 'bad'">
            B15 回执留在原处（同回执瓶号：{{ (trace.artifacts?.['同回执瓶号'] ?? []).join('、') }}）
          </li>
        </ul>
      </dd>
    </dl>

    <details class="tc-raw">
      <summary>查看追溯原始 JSON</summary>
      <pre>{{ JSON.stringify(trace, null, 2) }}</pre>
    </details>
  </div>
</template>

<script setup lang="ts">
import type { BottleTrace } from '@/api/instrument'

defineProps<{ trace: BottleTrace | null }>()

function shortHash(hash: unknown): string {
  return typeof hash === 'string' ? hash.slice(0, 12) : '—'
}
</script>

<style scoped>
.tc-wrap { border: 1px solid #cfdbd5; border-radius: 8px; background: #fbfdfb; padding: 12px; font-size: 13px; }
.tc-title { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }
.tc-title strong { color: #163e32; font-size: 15px; }
.tc-ok { font-size: 12px; border-radius: 999px; padding: 2px 10px; }
.tc-ok.is-ok { background: #dcfce7; color: #166534; }
.tc-ok.is-bad { background: #fee2e2; color: #991b1b; }
.tc-grid { display: grid; grid-template-columns: 130px 1fr; gap: 8px 12px; margin: 0; }
.tc-grid dt { color: #50665e; font-size: 12px; padding-top: 2px; }
.tc-grid dd { margin: 0; line-height: 1.7; }
.tc-grid code { background: #f1f5f9; padding: 1px 6px; border-radius: 4px; }
.tc-missing { color: #b42318; }
.tc-ev { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; }
.tc-ev li { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; background: #f6f9f7; border: 1px solid #e2ebe5; border-radius: 6px; padding: 4px 8px; }
.tc-chip { border-radius: 999px; padding: 1px 8px; font-size: 12px; background: #e6ede7; color: #344e40; }
.tc-chip.chip-cal { background: #e3edff; color: #1d4ed8; }
.tc-chip.chip-label { background: #e6f4ec; color: #175849; }
.tc-adopted { font-style: normal; background: #175849; color: #fff; border-radius: 999px; padding: 0 8px; font-size: 11px; }
.tc-art { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; }
.tc-art li.ok { color: #166534; }
.tc-art li.bad { color: #991b1b; }
.tc-raw { margin-top: 10px; }
.tc-raw pre { max-height: 320px; overflow: auto; background: #1e293b; color: #e2e8f0; border-radius: 8px; padding: 10px; font-size: 11px; }
@media (max-width: 720px) {
  .tc-grid { grid-template-columns: 1fr; gap: 2px; }
  .tc-grid dt { margin-top: 6px; }
}
</style>
