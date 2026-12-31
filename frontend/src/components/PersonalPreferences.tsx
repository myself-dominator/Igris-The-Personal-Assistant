import { useEffect, useState } from 'react';
import { fetchTtsHealth, personalPreferences, type PersonalPreferences as Preferences } from '../lib/api';

export function PersonalPreferences() {
  const [prefs, setPrefs] = useState<Preferences | null>(null);
  const [status, setStatus] = useState('');
  const [saving, setSaving] = useState(false);
  const [voices, setVoices] = useState<string[]>([]);

  useEffect(() => {
    let active = true;
    personalPreferences().then(
      (saved) => { if (active) setPrefs(saved); },
      (error) => { if (active) setStatus(error.message); },
    );
    void fetchTtsHealth().then((health) => {
      if (active) setVoices(health.voices ?? []);
    }).catch(() => {});
    return () => { active = false; };
  }, []);

  const save = async (values: Preferences) => {
    setSaving(true);
    setStatus('');
    try {
      setPrefs(await personalPreferences(values));
      setStatus(Object.keys(values).length ? 'Preferences saved.' : 'Saved preferences cleared.');
    } catch (error) {
      setStatus(error instanceof Error ? error.message : 'Could not save preferences.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-3">
      {prefs && (
        <form onSubmit={(event) => { event.preventDefault(); void save(prefs); }}>
          <fieldset disabled={saving} className="grid gap-3 sm:grid-cols-2">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={prefs.idle_check_ins !== false}
                onChange={(event) => setPrefs({ ...prefs, idle_check_ins: event.target.checked })} />
              Offer help when Igris is idle
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={prefs.pause_media_for_important_alerts === true}
                onChange={(event) => setPrefs({ ...prefs, pause_media_for_important_alerts: event.target.checked })} />
              Pause supported music apps for important alerts
            </label>
            <label>Voice ID
              <input className="block w-full" type="text" list="personal-voice-options" value={prefs.voice_id ?? ''} placeholder="Use the configured voice"
                onChange={(event) => setPrefs({ ...prefs, voice_id: event.target.value.trim() || undefined })} />
              <datalist id="personal-voice-options">{voices.map((voice) => <option key={voice} value={voice} />)}</datalist>
            </label>
            <label>Briefing tone
              <select className="block w-full" value={prefs.tone ?? ''} onChange={(event) => {
                setPrefs({ ...prefs, tone: (event.target.value || undefined) as Preferences['tone'] });
              }}>
                <option value="">No preference</option><option value="brief">Brief</option>
                <option value="conversational">Conversational</option><option value="formal">Formal</option>
              </select>
            </label>
            <label>Read first
              <select className="block w-full" value={prefs.first_priority ?? ''} onChange={(event) => {
                setPrefs({ ...prefs, first_priority: (event.target.value || undefined) as Preferences['first_priority'] });
              }}>
                <option value="">No preference</option><option value="email">Email</option>
                <option value="calendar">Calendar</option><option value="tasks">Tasks</option>
              </select>
            </label>
            <div className="flex gap-3">
              <label>Quiet from (IST)
                <input className="block" type="time" value={prefs.quiet_start ?? ''}
                  onChange={(event) => setPrefs({ ...prefs, quiet_start: event.target.value || undefined })} />
              </label>
              <label>Quiet until (IST)
                <input className="block" type="time" value={prefs.quiet_end ?? ''}
                  onChange={(event) => setPrefs({ ...prefs, quiet_end: event.target.value || undefined })} />
              </label>
            </div>
            <div className="flex gap-4">
              <button type="submit">Save preferences</button>
              <button type="button" onClick={() => void save({})}>Forget saved preferences</button>
            </div>
          </fieldset>
        </form>
      )}
      <p role="status">{status || (!prefs ? 'Loading preferences…' : '')}</p>
    </div>
  );
}
