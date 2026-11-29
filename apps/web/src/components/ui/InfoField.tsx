"use client";

import { cloneElement, isValidElement, type ReactElement, type ReactNode, useId } from "react";

import { InfoTip } from "@/components/ui/InfoTip";

/**
 * A labelled field with an info button that explains it.
 *
 * The button sits beside the label, not inside it: inside, its name would become
 * part of the field's own ("Version What Version means"), which a screen reader
 * then reads at every visit. So the label points at the control by id instead.
 */
export function InfoField({
  label,
  info,
  children,
}: {
  label: string;
  info: ReactNode;
  children: ReactNode;
}) {
  const fallback = useId();
  const control = isValidElement(children) ? (children as ReactElement<{ id?: string }>) : null;
  const id = control?.props.id ?? fallback;
  return (
    <div className="block space-y-1.5 text-sm">
      <span className="flex items-center gap-1">
        <label htmlFor={id} className="font-medium text-ink">
          {label}
        </label>
        <InfoTip label={label}>{info}</InfoTip>
      </span>
      {control ? cloneElement(control, { id }) : children}
    </div>
  );
}
