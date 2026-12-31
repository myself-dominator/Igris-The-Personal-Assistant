import { useEffect, useState } from 'react';

export interface ClockAngles {
  hour: number;
  minute: number;
  second: number;
}

/** Compute clockwise SVG rotation degrees (0–360) for hour, minute, and second hands. */
export function getClockAngles(date: Date): ClockAngles {
  const seconds = date.getSeconds();
  const minutes = date.getMinutes() + seconds / 60;
  const hours = (date.getHours() % 12) + minutes / 60;
  return {
    hour: hours * 30,
    minute: minutes * 6,
    second: seconds * 6,
  };
}

const HOUR_TICKS = Array.from({ length: 12 }, (_, i) => i);

export function AnalogClock({ now }: { now?: Date }) {
  const [currentTime, setCurrentTime] = useState<Date>(() => now ?? new Date());

  useEffect(() => {
    if (now) {
      setCurrentTime(now);
      return;
    }
    const interval = setInterval(() => {
      setCurrentTime(new Date());
    }, 500);
    return () => clearInterval(interval);
  }, [now]);

  const time = now ?? currentTime;
  const angles = getClockAngles(time);
  const timeLabel = [time.getHours(), time.getMinutes(), time.getSeconds()]
    .map(part => String(part).padStart(2, '0')).join(' : ');

  return (
    <div
      className="group/clock relative inline-flex w-[min(100%,28dvh,14.5rem)] items-center justify-center rounded-full select-none"
      style={{
        boxShadow: 'var(--shadow-sm)',
      }}
      title={timeLabel}
      tabIndex={0}
    >
      <svg
        width={232}
        height={232}
        viewBox="0 0 120 120"
        className="w-full max-w-[232px] h-auto"
        role="img"
        aria-label={`Analog clock showing ${timeLabel}`}
      >
        <circle
          cx="60"
          cy="60"
          r="56"
          fill="var(--color-bg-secondary)"
          stroke="var(--color-border)"
          strokeWidth="1"
        />
        <circle
          cx="60"
          cy="60"
          r="51"
          fill="none"
          stroke="var(--color-border-subtle)"
          strokeWidth="0.6"
        />

        {HOUR_TICKS.map((tick) => {
          const isCardinal = tick % 3 === 0;
          return (
            <line
              key={tick}
              x1="60"
              y1={isCardinal ? 9 : 10}
              x2="60"
              y2={isCardinal ? 16 : 14}
              stroke={isCardinal ? 'var(--color-text-secondary)' : 'var(--color-text-tertiary)'}
              strokeWidth={isCardinal ? 1.5 : 0.9}
              strokeLinecap="round"
              transform={`rotate(${tick * 30} 60 60)`}
            />
          );
        })}

        {/* Hour hand */}
        <line
          x1="60"
          y1="60"
          x2="60"
          y2="33"
          stroke="var(--color-text)"
          strokeWidth="2.6"
          strokeLinecap="round"
          transform={`rotate(${angles.hour} 60 60)`}
        />

        {/* Minute hand */}
        <line
          x1="60"
          y1="60"
          x2="60"
          y2="21"
          stroke="var(--color-text)"
          strokeWidth="1.8"
          strokeLinecap="round"
          transform={`rotate(${angles.minute} 60 60)`}
        />

        {/* Second hand */}
        <line
          x1="60"
          y1="70"
          x2="60"
          y2="17"
          stroke="var(--color-accent)"
          strokeWidth="0.9"
          strokeLinecap="round"
          transform={`rotate(${angles.second} 60 60)`}
        />

        {/* Center cap */}
        <circle cx="60" cy="60" r="2.8" fill="var(--color-accent)" />
        <circle cx="60" cy="60" r="1.2" fill="var(--color-bg-secondary)" />
      </svg>
      <span
        aria-hidden="true"
        className="pointer-events-none absolute top-full mt-2 z-10 whitespace-nowrap rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] px-2 py-1 font-mono text-xs opacity-0 transition-opacity group-hover/clock:opacity-100 group-focus-visible/clock:opacity-100"
      >
        {timeLabel}
      </span>
    </div>
  );
}
