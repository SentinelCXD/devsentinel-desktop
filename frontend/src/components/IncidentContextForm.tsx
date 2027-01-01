import { useEffect, useRef } from 'react';
import type { IncidentContextDraft, IncidentSeverity } from '../incident';

const inputClass = 'mt-1.5 min-h-9 w-full min-w-0 rounded-lg border border-line-strong bg-canvas px-2.5 py-2 text-sm text-foreground placeholder:text-subtle focus-visible:outline-2 focus-visible:outline-accent-line disabled:opacity-70';

export default function IncidentContextForm({ value, onChange, locked, hasContext, error }: {
  value: IncidentContextDraft;
  onChange: (next: IncidentContextDraft) => void;
  locked: boolean;
  hasContext: boolean;
  error: string;
}) {
  const details = useRef<HTMLDetailsElement>(null);
  useEffect(() => { if (error && details.current) details.current.open = true; }, [error]);
  const update = <K extends keyof IncidentContextDraft>(key: K, next: IncidentContextDraft[K]) =>
    onChange({ ...value, [key]: next });
  const textInput = (key: keyof Omit<IncidentContextDraft, 'severity'>, label: string, limit: number, placeholder = '') => (
    <label className="block min-w-0 text-xs text-muted" key={key}>{label}
      <input className={inputClass} value={value[key]} onChange={(event) => update(key, event.target.value)} maxLength={limit} placeholder={locked ? '未提供' : placeholder} />
    </label>
  );
  const textArea = (key: keyof Omit<IncidentContextDraft, 'severity'>, label: string, placeholder = '', maxLength?: number) => (
    <label className="block min-w-0 text-xs text-muted" key={key}>{label}
      <textarea className={`${inputClass} max-h-40 resize-y`} rows={2} value={value[key]}
        onChange={(event) => update(key, event.target.value)} placeholder={locked ? '未提供' : placeholder} maxLength={maxLength} />
    </label>
  );
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return (
    <details ref={details} className="rounded-xl border border-line bg-surface px-4 py-3 text-sm">
      <summary className="cursor-pointer text-foreground">
        <span className="font-medium">事故上下文</span>
        <span className="ml-2 text-xs text-muted">
          {locked ? hasContext ? `${value.service || '服务待核对'} · ${value.environment || '环境未知'} · 已固定` : '本调查未填写'
            : '选填 · 服务、环境与故障时间'}
        </span>
      </summary>
      <div className="mt-3 space-y-4">
        <p className="text-xs leading-5 text-muted">
          {locked ? '范围已随首次提问保存。要更换事故范围，请新建调查。'
            : '填写已知范围，帮助关联本次调查的证据。留空表示未知，首次发送后固定。'}
          {' '}所填信息仍需现场证据核对。
        </p>
        {error && <p role="alert" className="rounded-lg bg-danger-tint px-3 py-2 text-xs leading-5 text-danger">{error}</p>}
        <fieldset disabled={locked} className="min-w-0 space-y-4">
          <div className="grid min-w-0 gap-3 sm:grid-cols-2">
            {textInput('service', '服务', 120, 'order-service')}
            {textInput('environment', '环境', 80, 'production / staging')}
            <label className="block min-w-0 text-xs text-muted">故障开始时间
              <input className={inputClass} type="datetime-local" step="0.001" value={value.started_at}
                onChange={(event) => update('started_at', event.target.value)} />
            </label>
            <label className="block min-w-0 text-xs text-muted">故障结束时间
              <input className={inputClass} type="datetime-local" step="0.001" value={value.ended_at}
                onChange={(event) => update('ended_at', event.target.value)} />
            </label>
          </div>
          <p className="text-xs text-muted">时间按本机时区 {timeZone} 填写，保存为 UTC。</p>
          <details className="min-w-0 border-t border-line pt-3" open={locked && hasContext ? true : undefined}>
            <summary className="cursor-pointer text-xs text-secondary">更多上下文：编号、发布、请求与影响</summary>
            {!locked && <p className="mt-2 text-xs leading-5 text-muted">
              可同时附上部署和业务日志（JSONL 或 key=value）。请保留带时区的时间、服务、环境、成功状态和完整 SHA。
              有 previous_sha 时可对比发布前后代码；请求与 Trace 按完整 ID 匹配。
            </p>}
            <div className="mt-3 grid min-w-0 gap-3 sm:grid-cols-2">
              {textInput('incident_id', '事故编号', 200, 'INC-1234')}
              <label className="block min-w-0 text-xs text-muted">严重程度
                <select className={inputClass} value={value.severity}
                  onChange={(event) => update('severity', event.target.value as IncidentSeverity)}>
                  <option value="unknown">未知</option><option value="low">低</option><option value="medium">中</option>
                  <option value="high">高</option><option value="critical">紧急</option>
                </select>
              </label>
              {textInput('region', '区域', 120, 'cn-east-1')}
              {textInput('cluster', '集群', 160, 'orders-prod')}
              {textInput('namespace', 'Namespace', 160, 'commerce')}
              {textInput('release_id', '发布版本 / 镜像 / 完整 SHA', 200, 'release-2026.12.24')}
              {textInput('deployment_id', '部署 / 变更编号', 200, 'deploy-5678')}
              {textArea('request_ids', '请求 ID（每行一个）', 'req-abc123')}
              {textArea('trace_ids', 'Trace ID（每行一个）', 'trace-abc123')}
              {textArea('affected_components', '相关组件（每行一个）', 'inventory-service')}
              {textArea('labels', '查询标签（每行 key=value）', 'team=commerce')}
              {textArea('summary', '事故摘要', '告警或用户可见症状', 1000)}
              {textArea('impact', '已知影响', '受影响的用户、接口或业务范围', 1500)}
            </div>
          </details>
        </fieldset>
      </div>
    </details>
  );
}
