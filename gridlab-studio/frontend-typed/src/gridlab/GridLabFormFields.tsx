import { useEffect, useState } from "react";

import { numberFieldError, sortActions } from "./configuration";
import type { ActionOption } from "./configuration";

export function NumberField({
  label,
  value,
  onChange,
  min,
  max,
  step,
  hint,
  error,
}: {
  label: string;
  value: number | undefined;
  onChange(value: number | undefined): void;
  min?: number;
  max?: number;
  step?: number;
  hint?: string;
  error?: string;
}) {
  const fieldId = label.replace(/\s+/g, "-").toLowerCase();
  const hintId = `${fieldId}-hint`;
  const errorId = `${fieldId}-error`;
  const [text, setText] = useState(value === undefined ? "" : String(value));

  useEffect(() => {
    setText(value === undefined ? "" : String(value));
  }, [value]);

  const computedError = error ?? numberFieldError(value, label, min, max);
  const describedBy = [hint ? hintId : undefined, computedError ? errorId : undefined].filter(Boolean).join(" ") || undefined;

  return (
    <label htmlFor={fieldId} className={computedError ? "field-invalid" : undefined}>
      {label}
      <input
        id={fieldId}
        type="number"
        step={step}
        inputMode="decimal"
        value={text}
        aria-invalid={computedError ? true : undefined}
        aria-describedby={describedBy}
        onChange={(event) => {
          const raw = event.currentTarget.value;
          setText(raw);
          if (raw.trim() === "") {
            onChange(undefined);
            return;
          }
          const parsed = Number(raw.replace(",", "."));
          onChange(Number.isFinite(parsed) ? parsed : undefined);
        }}
      />
      {hint && <small id={hintId} className="field-hint">{hint}</small>}
      {computedError && <small id={errorId} className="field-error" role="alert">{computedError}</small>}
    </label>
  );
}

export function ActionPolicyField({
  label,
  value,
  onChange,
  actionOptions,
  hint,
  error,
}: {
  label: string;
  value: string[];
  onChange(value: string[]): void;
  actionOptions: ActionOption[];
  hint?: string;
  error?: string;
}) {
  const groupId = label.replace(/\s+/g, "-").toLowerCase();
  const hintId = `${groupId}-hint`;
  const errorId = `${groupId}-error`;
  const describedBy = [hint ? hintId : undefined, error ? errorId : undefined].filter(Boolean).join(" ") || undefined;

  function toggle(token: string, checked: boolean) {
    const next = checked ? [...value, token] : value.filter((item) => item !== token);
    onChange(sortActions(next, actionOptions));
  }

  return (
    <fieldset
      className={error ? "action-policy-field field-invalid" : "action-policy-field"}
      aria-describedby={describedBy}
    >
      <legend>{label}</legend>
      <div className="action-token-list" role="group" aria-label={label}>
        {actionOptions.map((option) => (
          <label key={option.key} className="action-token-option" htmlFor={`${groupId}-${option.key}`}>
            <input
              id={`${groupId}-${option.key}`}
              type="checkbox"
              value={option.key}
              checked={value.includes(option.key)}
              aria-invalid={error ? true : undefined}
              onChange={(event) => toggle(option.key, event.currentTarget.checked)}
            />
            <span>
              <strong>{option.label}</strong>
              <small>{option.description}</small>
            </span>
          </label>
        ))}
      </div>
      {hint && <small id={hintId} className="field-hint">{hint}</small>}
      {error && <small id={errorId} className="field-error" role="alert">{error}</small>}
    </fieldset>
  );
}
