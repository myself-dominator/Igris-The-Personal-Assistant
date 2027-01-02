import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router';
import { Check, Circle, RefreshCw, X } from 'lucide-react';
import { toast } from 'sonner';
import { apiFetch, isTauri } from '../../lib/api';
import { getSyncStatus, listConnectors, triggerSync } from '../../lib/connectors-api';

const sections = ['Tasks', 'Background', 'Sources'] as const;
type Section = typeof sections[number];
type Row = { id: string; title: string; detail: string; action?: 'Complete' | 'Cancel' | 'Sync' | 'Connect' };
type Task = { id: string; title: string; remind_at?: string; reminded_at?: string };
type Job = { id: string; title: string; status: string; message: string };

function localTime(value: string) {
  return new Date(value).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

async function loadRows(section: Section): Promise<Row[]> {
  if (section === 'Sources') {
    const sources = (await listConnectors()).filter(s => s.connected || s.oauth_setup?.has_credentials);
    return Promise.all(sources.map(async (source): Promise<Row> => {
      const id = source.connector_id;
      const title = source.display_name;
      if (!source.connected) return { id, title, detail: 'Reconnect account', action: 'Connect' };
      const sync = await getSyncStatus(id).catch(() => null);
      if (!sync) return { id, title, detail: 'Status unavailable' };
      const stale = sync.poll_seconds && sync.last_sync &&
        Date.now() - Date.parse(sync.last_sync) >= 2000 * sync.poll_seconds;
      const last = sync.last_sync
        ? (stale ? 'Out of date · Last sync ' : 'Last sync ') + localTime(sync.last_sync) : 'First sync pending';
      if (sync.needs_review) return { id, title, detail: 'Check account · ' + last, action: 'Connect' };
      const detail = sync.retry_at ? 'Retry ' + localTime(sync.retry_at) + ' · ' + last
        : sync.state === 'idle' ? last : sync.state + ' · ' + last;
      return { id, title, detail, action: sync.retry_at || ['syncing', 'stopping'].includes(sync.state) ? undefined : 'Sync' };
    }));
  }
  const response = await apiFetch(section === 'Tasks' ? '/v1/tasks' : '/v1/tasks/jobs?limit=12');
  if (!response.ok) throw new Error('Could not load activity');
  const data = await response.json();
  if (section === 'Tasks') {
    return data.tasks.map((task: Task) => ({
      id: task.id, title: task.title, action: 'Complete',
      detail: task.reminded_at ? 'Reminder delivered' : task.remind_at ? localTime(task.remind_at) : '',
    }));
  }
  return data.jobs.map((job: Job) => ({
    id: job.id, title: job.title, detail: job.status.replace(/_/g, ' ') + (job.message ? ' · ' + job.message : ''),
    action: ['running', 'queued'].includes(job.status) ? 'Cancel' : undefined,
  }));
}

export function ActivityShelf() {
  const navigate = useNavigate();
  const [section, setSection] = useState<Section>('Tasks');
  const [rows, setRows] = useState<Row[]>();
  const [failed, setFailed] = useState(false);
  const [pending, setPending] = useState<string>();
  const [rotations, setRotations] = useState(0);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let disposed = false;
    let loading = false;
    async function refresh() {
      if (document.hidden || loading) return;
      loading = true;
      try {
        const data = await loadRows(section);
        if (!disposed) { setRows(data); setFailed(false); }
      } catch {
        if (!disposed) setFailed(true);
      } finally { loading = false; }
    }
    void refresh();
    const timer = window.setInterval(refresh, section === 'Background' ? 5000 : 30000);
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('igris-activity', refresh);
    return () => {
      disposed = true;
      window.clearInterval(timer);
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', refresh);
      window.removeEventListener('igris-activity', refresh);
    };
  }, [section, revision]);

  async function queueBriefing() {
    setPending('briefing');
    try {
      const response = await apiFetch('/v1/tasks/briefing/run', {
        method: 'POST', headers: { 'X-Igris-Client': isTauri() ? 'desktop' : 'web' },
      });
      if (!response.ok) throw new Error();
      toast.success('Briefing queued. The result will appear in Notifications.');
      setRevision(v => v + 1);
    } catch { toast.error('Could not verify the briefing. Check Background before retrying.'); }
    finally { setPending(undefined); }
  }

  async function act(row: Row) {
    if (pending) return;
    if (row.action === 'Connect') return navigate('/data-sources');
    if (row.action === 'Cancel' && !window.confirm('Request cancellation of “' + row.title + '”?')) return;
    setPending(row.id);
    try {
      if (row.action === 'Sync') await triggerSync(row.id);
      else {
        const id = encodeURIComponent(row.id);
        const path = row.action === 'Complete' ? id + '/complete' : 'jobs/' + id + '/cancel';
        const response = await apiFetch('/v1/tasks/' + path, { method: 'POST', headers: { 'X-Igris-Client': isTauri() ? 'desktop' : 'web' } });
        if (!response.ok || (await response.json()).ok === false) throw new Error();
      }
    } catch { toast.error('Could not verify the change. Check the refreshed status.'); }
    finally { setPending(undefined); setRevision(v => v + 1); }
  }

  return <section className="activity-shelf" aria-label="Personal activity">
    <div className="activity-nav">
      {sections.map(name => <button type="button" key={name} aria-pressed={name === section}
        onClick={() => {
          if (section === name) return;
          setRows(undefined);
          setFailed(false);
          setSection(name);
        }}>{name}</button>)}
      <button type="button" aria-label="Refresh activity" onClick={() => {
        setRotations(v => v + 1);
        setRevision(v => v + 1);
      }}><RefreshCw key={rotations} className={rotations ? 'refresh-turn' : ''} size={14} /></button>
    </div>
    {section === 'Background' && <button className="source-link" type="button" disabled={!!pending || rows?.some(row => row.title === 'Personal briefing' && row.action === 'Cancel')}
      onClick={() => void queueBriefing()}>Prepare briefing</button>}
    {failed && <p role="status">Can’t refresh right now. {rows && 'Showing the last available details.'}</p>}
    {!failed && !rows && <p role="status">Loading…</p>}
    {!failed && rows?.length === 0 && (section === 'Sources'
      ? <button type="button" className="source-link" onClick={() => navigate('/data-sources')}>Connect a source</button>
      : <p>{section === 'Tasks' ? 'No open tasks' : 'No recent jobs'}</p>)}
    <div className="activity-list">
      {rows?.map(row => <div className="activity-row" key={row.id}>
        {row.action === 'Complete' && <button type="button" className="complete-task" disabled={!!pending}
          aria-label={'Complete ' + row.title} onClick={() => void act(row)}><Circle size={16}/><Check size={16}/></button>}
        <div><strong>{row.title}</strong>{row.detail && <span>{row.detail}</span>}</div>
        {row.action && row.action !== 'Complete' && <button type="button" disabled={!!pending}
          onClick={() => void act(row)}>{row.action === 'Cancel' ? <X size={14}/> : null}{row.action}</button>}
      </div>)}
    </div>
  </section>;
}
