import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { AnalogClock, getClockAngles } from './AnalogClock';

describe('AnalogClock', () => {
  it('computes hand angles accurately for 3:15:30', () => {
    const date = new Date(2026, 0, 1, 15, 15, 30);
    const angles = getClockAngles(date);

    expect(angles.second).toBe(180);
    expect(angles.minute).toBe(93);
    expect(angles.hour).toBeCloseTo(97.75, 5);
  });

  it('renders an accessible SVG analog clock', () => {
    const date = new Date(2026, 0, 1, 6, 0, 0);
    const html = renderToStaticMarkup(<AnalogClock now={date} />);

    expect(html).toContain('role="img"');
    expect(html).toContain('Analog clock showing');
    expect(html).toContain('rotate(180 60 60)');
  });
});
