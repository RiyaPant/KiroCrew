import { useId } from 'react'
import { i18nT } from '../../i18n/t'
import { NOVA_SONIC } from './NovaSonicSetup'

/** What the voice of the provider in use does: talk by itself and give work to agents, or take
 *  down what the person says for Kiro Crew's agent. Each is a short name and one press. The one
 *  that sends more than the voice says so in one line while it is picked; the guide says the rest. */
export function LiveVoiceMode({ provider, name, converses, pending, onPick }: { provider: string; name: string; converses: boolean; pending: boolean; onPick: (converse: boolean) => void }) {
  const group = useId()
  const lineId = useId()
  // The one that may do the most comes first.
  const options: { key: string; converse: boolean; title: string; line?: string }[] = [
    {
      key: 'talks',
      converse: true,
      title: i18nT('desktopAgent.talk.talks'),
      line: name === NOVA_SONIC ? i18nT('desktopAgent.talk.talks_sends') : i18nT('desktopAgent.talk.talks_sends_to', { provider }),
    },
    { key: 'reads', converse: false, title: i18nT('desktopAgent.talk.reads') },
  ]
  const line = options.find(o => o.converse === converses)?.line
  return (
    // no-config-key: keystone duplex_voice_choice.json, not a config path
    <div role="radiogroup" aria-label={i18nT('desktopAgent.talk.mode', { provider })} className="flex flex-wrap gap-x-4 gap-y-1.5 py-1.5" data-testid="live-voice-mode">
      {options.map(({ key, converse, title, line: own }) => (
        <label key={key} className="flex cursor-pointer items-center gap-2 text-[13px] text-text">
          <input
            type="radio"
            name={group}
            checked={converses === converse}
            disabled={pending}
            onChange={() => onPick(converse)}
            aria-label={title}
            aria-describedby={own && converses === converse ? lineId : undefined}
            className="accent-[var(--accent)]"
            data-testid={`live-voice-${key}`}
          />
          {title}
        </label>
      ))}
      {line && <p id={lineId} className="m-0 basis-full text-[12px] text-muted" data-testid="live-voice-line">{line}</p>}
    </div>
  )
}
