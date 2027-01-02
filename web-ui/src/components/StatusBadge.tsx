import type { ReactNode } from 'react';
import type { BadgeTone } from '../lib/format';

const TONE_CLASSES: Record<BadgeTone, string> = {
  verified: 'bg-verified-container text-on-verified-container',
  warning: 'bg-warning-container text-on-warning-container',
  danger: 'bg-danger-container text-on-danger-container',
  primary: 'bg-light-primary-container text-light-on-primary-container',
  neutral: 'bg-light-surface-container text-light-on-surface-variant',
};

interface StatusBadgeProps {
  tone: BadgeTone;
  children: ReactNode;
  icon?: ReactNode;
  className?: string;
}

export function StatusBadge({ tone, children, icon, className = '' }: StatusBadgeProps) {
  return (
    <span
      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold leading-4 whitespace-nowrap ${TONE_CLASSES[tone]} ${className}`}
    >
      {icon}
      <span>{children}</span>
    </span>
  );
}
