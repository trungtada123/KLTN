import type { SVGProps } from "react";

/** Compact orbital star shared with the browser favicon. */
export function AstroFiLogo({ size = 24, className, ...props }: SVGProps<SVGSVGElement> & { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg" className={className} {...props}>
      <rect width="64" height="64" rx="16" fill="#102B35" />
      <path d="M32 7C36 25 39 28 57 32C39 36 36 39 32 57C28 39 25 36 7 32C25 28 28 25 32 7Z" fill="#42CFC1" />
      <path d="M32 7C36 25 39 28 57 32L32 32V7Z" fill="#D4F5EA" />
      <path d="M32 32L32 57C28 39 25 36 7 32H32Z" fill="#168F91" />
      <path d="M32 25L39 32L32 39L25 32Z" fill="#102B35" />
      <ellipse cx="32" cy="32" rx="29" ry="12" transform="rotate(-32 32 32)" stroke="#E7BE68" strokeWidth="2.6" />
      <circle cx="53" cy="16" r="4" fill="#E7BE68" stroke="#102B35" strokeWidth="1.5" />
    </svg>
  );
}
