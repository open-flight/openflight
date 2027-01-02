import { useState } from 'react';

interface SliderControlProps {
  label: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  unit?: string;
  disabled?: boolean;
  onChange: (value: number) => void;
}

export function SliderControl({ label, value, min, max, step = 1, unit = '', disabled, onChange }: SliderControlProps) {
  const [localValue, setLocalValue] = useState(value);
  const [prevValue, setPrevValue] = useState(value);
  const [dragging, setDragging] = useState(false);

  if (prevValue !== value) {
    setPrevValue(value);
    if (!dragging) {
      setLocalValue(value);
    }
  }

  const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    setDragging(true);
    setLocalValue(parseInt(e.target.value, 10));
  };

  const handleRelease = () => {
    setDragging(false);
    if (localValue !== value) {
      onChange(localValue);
    }
  };

  return (
    <div className={`slider-control ${disabled ? 'slider-control--disabled' : ''}`}>
      <div className="slider-control__header">
        <span className="slider-control__label">{label}</span>
        <span className="slider-control__value">
          {localValue}
          {unit}
        </span>
      </div>
      <input
        type="range"
        className="slider-control__input"
        min={min}
        max={max}
        step={step}
        value={localValue}
        disabled={disabled}
        onChange={handleChange}
        onMouseUp={handleRelease}
        onTouchEnd={handleRelease}
        onKeyUp={handleRelease}
        aria-label={label}
      />
      <div className="slider-control__range">
        <span>
          {min}
          {unit}
        </span>
        <span>
          {max}
          {unit}
        </span>
      </div>
    </div>
  );
}
