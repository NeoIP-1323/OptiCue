import { useLayoutEffect, useRef } from "react";
import { Check, RotateCcw } from "lucide-react";
import { BILINGUAL_SECONDARY_SCALE } from "./ass";
import { changeStyle, fonts, hasStyle, styleFor, type CaptionStyle, type TrackStyles } from "./captionStyles";
import type { Version } from "./drafts";

const colours = [
  ["White", "#ffffff"], ["Gold", "#ffd16c"], ["Peach", "#ff986b"],
  ["Mint", "#73efc3"], ["Sky", "#85d5ff"], ["Lilac", "#d4b6ff"],
];

interface Props {
  track: TrackStyles;
  number: number;
  id: number;
  label: string;
  single: boolean;
  onScope: (single: boolean) => void;
  onChange: (track: TrackStyles) => void;
  bilingualTracks?: {
    active: Version;
    sourceLabel: string;
    targetLabel: string;
    onSelect: (version: Version) => void;
  };
}

export function CaptionPanel({ track, number, id, label, single, onScope, onChange, bilingualTracks }: Props) {
  const style = single ? styleFor(track, id) : track.base;
  const update = (patch: Partial<CaptionStyle> | null) => onChange(changeStyle(track, single ? id : null, patch));
  return <section className="se-style" aria-label="Subtitle style">
    {bilingualTracks && (
      <div>
        <div className="se-between"><strong>Bilingual line</strong><span>{bilingualTracks.active === "translated" ? "Primary" : "Secondary · 72%"}</span></div>
        <div className="se-options" role="group" aria-label="Choose bilingual line to style">
          <button aria-pressed={bilingualTracks.active === "translated"} onClick={() => bilingualTracks.onSelect("translated")}>
            {bilingualTracks.targetLabel}
          </button>
          <button aria-pressed={bilingualTracks.active === "original"} onClick={() => bilingualTracks.onSelect("original")}>
            {bilingualTracks.sourceLabel}
          </button>
        </div>
      </div>
    )}
    <div>
      <div className="se-between"><strong>Apply to</strong><span>{label}</span></div>
      <div className="se-options" role="group" aria-label="Apply style to">
        <button aria-pressed={!single} onClick={() => onScope(false)}>All subtitles</button>
        <button aria-pressed={single} onClick={() => onScope(true)}>Selected line #{number}</button>
      </div>
      {!single && track.lines[id] && <p>Line #{number} has custom styling. Changing a setting here updates it on every line.</p>}
    </div>
    <label>Font
      <select value={style.font} onChange={event => update({ font: event.target.value })}>
        {fonts.map(font => <option key={font} style={{fontFamily: font}}>{font}</option>)}
      </select>
    </label>
    <div>
      <div className="se-between"><label htmlFor="caption-size">Size</label><span>{style.size} px</span></div>
      <input type="range" id="caption-size" min="24" max="64" step="1" value={style.size}
        onChange={event => update({ size: event.target.valueAsNumber })}/>
    </div>
    <div>
      <div className="se-between"><strong>Text colour</strong><span>{style.colour.toUpperCase()}</span></div>
      <div className="se-swatches">
        {colours.map(([name, colour]) => <button key={name} title={name} aria-label={name}
          aria-pressed={style.colour === colour} style={{ background: colour }} onClick={() => update({ colour })}>
          {style.colour === colour && <Check/>}
        </button>)}
        <input type="color" aria-label="Custom text colour" title="Custom text colour" value={style.colour}
          onChange={event => update({ colour: event.target.value })}/>
      </div>
    </div>
    <div className="se-checks">
      {([["bold", "Bold"], ["outline", "Outline"], ["backing", "Background"]] as const).map(([key, name]) =>
        <label key={key}><input type="checkbox" checked={style[key]}
          onChange={event => update({ [key]: event.target.checked })}/>{name}</label>)}
    </div>
    <div>
      <strong>Position</strong>
      <div className="se-options" role="group" aria-label="Subtitle position">
        {(["top", "centre", "bottom"] as const).map(pos =>
          <button key={pos} aria-pressed={style.position === pos} onClick={() => update({ position: pos })}>
            {pos[0].toUpperCase() + pos.slice(1)}
          </button>)}
      </div>
    </div>
    <div className="se-style-foot">
      <button onClick={() => update(null)} disabled={single ? !track.lines[id] : !hasStyle(track)}>
        <RotateCcw/>{single ? "Reset line style" : "Reset all styles"}
      </button>
      <p>ASS keeps your styling. SRT and VTT save text and timing only.</p>
    </div>
  </section>;
}

export function wrapHint(text: string, rows: number, clipped: boolean) {
  const breaks = text.split(/\r\n?|\n|\u2028|\u2029/).length - 1;
  const soft = Math.max(0, rows - breaks - 1);
  if (!clipped && !breaks && !soft) return "";
  return [
    clipped ? "Caption extends beyond the picture" : rows + " preview rows",
    breaks && (breaks === 1 ? "1 saved break" : breaks + " saved breaks"),
    soft && (soft === 1 ? "1 soft wrap" : soft + " soft wraps"),
    (clipped || rows > 2) && "Try a smaller font or split the line",
  ].filter(Boolean).join(" · ");
}

export function Caption({ style, text, secondaryText, secondaryStyle, ratio, onWrap }: {
  style: CaptionStyle;
  text: string;
  secondaryText?: string;
  secondaryStyle?: CaptionStyle;
  ratio?: number;
  onWrap?: (hint: string) => void;
}) {
  const caption = useRef<HTMLSpanElement>(null);
  const sub = secondaryText?.trim() ? secondaryText : undefined;
  const subStyle = secondaryStyle ?? style;
  const subSize = Math.max(18, Math.round(subStyle.size * BILINGUAL_SECONDARY_SCALE));
  const fullText = sub !== undefined ? `${text}\n${sub}` : text;
  useLayoutEffect(() => {
    const box = caption.current;
    const picture = box?.parentElement;
    if (!onWrap || !box || !picture) return;
    // Measure actual rendered lines after font fallback, shaping and wrapping.
    // The preview never writes those line breaks into the editable track.
    const measure = () => {
      const bounds = box.getBoundingClientRect();
      const frame = picture.getBoundingClientRect();
      const line = parseFloat(getComputedStyle(box).lineHeight);
      if (!line || !frame.width || !frame.height) return;
      const clipped = bounds.top < frame.top - 1 || bounds.bottom > frame.bottom + 1
        || box.scrollWidth > box.clientWidth + 1;
      onWrap(wrapHint(fullText, Math.round(bounds.height / line), clipped));
    };
    const observer = new ResizeObserver(measure);
    observer.observe(picture);
    observer.observe(box);
    measure();
    return () => observer.disconnect();
  }, [
    onWrap, fullText, ratio, style.font, style.size, style.bold, style.backing, style.position,
    subStyle.font, subSize, subStyle.bold, subStyle.backing,
  ]);
  // Match object-fit: contain so captions stay inside the picture on portrait
  // clips and on wide screens with letterboxing. ASS also uses a 720px canvas.
  return <span className="se-picture" style={ratio ? {
    width: `min(100cqw, ${ratio * 100}cqh)`, height: `min(100cqh, ${100 / ratio}cqw)`,
  } : undefined}>
    <span ref={caption} className={`se-caption se-${style.position}`} dir="auto" style={{
      fontFamily: `"${style.font}", "Microsoft JhengHei", "Yu Gothic UI", sans-serif`,
      fontSize: `${style.size / 7.2}cqh`,
      fontWeight: style.bold ? 700 : 400,
      color: style.colour,
    }}>
      <span style={{
        WebkitTextStroke: style.outline ? ".1em #101425" : undefined,
        background: style.backing ? "#101425cc" : undefined,
        padding: style.backing ? ".06em .18em" : undefined,
      }}>{text}</span>
      {sub !== undefined && <>
        {"\n"}
        <span className="se-caption-secondary" style={{
          fontFamily: `"${subStyle.font}", "Microsoft JhengHei", "Yu Gothic UI", sans-serif`,
          fontSize: `${subSize / 7.2}cqh`,
          fontWeight: subStyle.bold ? 600 : 400,
          color: subStyle.colour,
          opacity: subStyle.colour === style.colour ? 0.88 : 1,
          WebkitTextStroke: subStyle.outline ? ".1em #101425" : undefined,
          background: subStyle.backing ? "#101425cc" : undefined,
          padding: subStyle.backing ? ".06em .18em" : undefined,
        }}>{sub}</span>
      </>}
    </span>
  </span>;
}
