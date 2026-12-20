import {useState} from 'react';
import {href} from '../app/router';
import {useOperation} from '../interaction/model';
import {Card, KV, PageHead, Segmented, Tag} from './ui';

interface ProviderCredential {
  id: string;
  name: string;
  env_var: string;
  description: string;
  docs_url: string;
  placeholder: string;
  configured: boolean;
  source: 'file' | 'env' | 'none';
  masked: string;
  updated_at: string | null;
}

interface CredentialsResponse {
  providers: ProviderCredential[];
}

type SettingsTab = 'api' | 'service';

const TABS: {value: SettingsTab; label: string}[] = [
  {value: 'api', label: 'API 密钥'},
  {value: 'service', label: '服务与存储'},
];

export default function Settings({tab = 'api'}: {tab?: SettingsTab}) {
  const activeTab: SettingsTab = tab === 'service' ? 'service' : 'api';
  const creds = useOperation<CredentialsResponse>('apple:settings:credentials', 'settings.credentials', {}, true, true);
  const saveOp = useOperation<CredentialsResponse>('apple:settings:credentials:save', 'settings.credentials.save', {}, false);
  const service = useOperation<{root?: string}>('apple:shell:service', 'service.info');

  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<{id: string; ok: boolean; text: string} | null>(null);

  const providers = (saveOp.value?.providers ?? creds.value?.providers ?? []);

  async function handleSave(id: string, value: string) {
    setBusyId(id);
    setNotice(null);
    try {
      await saveOp.invoke({id, value});
      await creds.invoke({});
      setDrafts(prev => ({...prev, [id]: ''}));
      setNotice({id, ok: true, text: value.trim() ? '已保存至本机，采集与雷达立即生效' : '已清除本地密钥'});
    } catch (err) {
      setNotice({id, ok: false, text: err instanceof Error ? err.message : '保存失败'});
    } finally {
      setBusyId(null);
    }
  }

  return <div className="settings-page" data-od-id="settings-page">
    <PageHead
      title="设置"
      subtitle="集中管理外部数据源 API 密钥与本地服务配置"
      actions={
        <Segmented
          label="设置分区"
          options={TABS}
          value={activeTab}
          onChange={next => { window.location.hash = href({name: 'settings', tab: next}); }}
        />
      }
    />

    {activeTab === 'api' && <div className="settings-stack">
      <Card
        title="外部数据源 API 密钥"
        hint="集中管理 · 仅保存在本机 data/credentials.json（0600 权限，不入 Git）"
        id="settings-api-card"
      >
        {!providers.length && !creds.value && <div className="empty">正在读取密钥配置…</div>}
        {!providers.length && !!creds.value && <div className="empty">暂无可配置的外部数据源</div>}
        <div className="cred-list">
          {providers.map(item => {
            const draft = drafts[item.id] ?? '';
            const saving = busyId === item.id;
            const statusTone = item.source === 'file' ? 'green' : item.source === 'env' ? 'blue' : 'amber';
            const statusLabel = item.source === 'file'
              ? '已配置 · 本地保存'
              : item.source === 'env'
                ? `已配置 · 环境变量 ${item.env_var}`
                : '未配置';
            return <div key={item.id} className="cred-item" data-od-id={`cred-${item.id}`}>
              <div className="cred-head">
                <div>
                  <div className="cred-title">
                    <span>{item.name}</span>
                    <Tag tone={statusTone}>{statusLabel}</Tag>
                  </div>
                  <p className="cred-desc">{item.description}</p>
                </div>
                <a className="cred-link" href={item.docs_url} target="_blank" rel="noreferrer">
                  获取免费密钥 ↗
                </a>
              </div>

              <div className="cred-meta">
                <span>环境变量：<code>{item.env_var}</code></span>
                {item.configured && <span>当前密钥：<code>{item.masked}</code></span>}
              </div>

              <div className="cred-form">
                <input
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  className="cred-input"
                  placeholder={item.configured ? '输入新密钥以覆盖…' : item.placeholder}
                  value={draft}
                  disabled={saving}
                  onChange={e => setDrafts(prev => ({...prev, [item.id]: e.target.value}))}
                  onKeyDown={e => {
                    if (e.key === 'Enter' && draft.trim() && !saving) void handleSave(item.id, draft);
                  }}
                />
                <button
                  type="button"
                  className="btn primary"
                  disabled={saving || !draft.trim()}
                  onClick={() => void handleSave(item.id, draft)}
                >
                  {saving ? '保存中…' : '保存'}
                </button>
                {item.source === 'file' && <button
                  type="button"
                  className="btn"
                  disabled={saving}
                  onClick={() => void handleSave(item.id, '')}
                >
                  清除
                </button>}
              </div>

              {notice && notice.id === item.id && (
                <div className={`cred-notice ${notice.ok ? 'ok' : 'err'}`}>{notice.text}</div>
              )}
            </div>;
          })}
        </div>
      </Card>
    </div>}

    {activeTab === 'service' && <div className="settings-stack">
      <Card title="本地服务与密钥安全" id="settings-service-card">
        <KV items={[
          {name: '服务状态', value: service.value?.root ? '已连接' : '未连接'},
          {name: '工作目录', value: service.value?.root ?? '—'},
          {name: '密钥存储位置', value: 'data/credentials.json（仅属主可读写，已被 .gitignore 忽略）'},
          {name: '优先级规则', value: '显式请求参数 > 本地设置保存 > 系统环境变量'},
        ]} />
      </Card>
    </div>}
  </div>;
}
