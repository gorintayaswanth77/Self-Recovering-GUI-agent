import React from "react";

export function BrandUnderline() {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 118 10"
      className="h-2.5 w-24 text-[#355B43]"
      fill="none"
    >
      <path
        d="M2 6.5C28 2.5 72 2.2 115 5.8"
        stroke="currentColor"
        strokeWidth="2.2"
        strokeLinecap="round"
      />
      <path
        d="M14 8.5C45 6.8 82 6.4 104 7.8"
        stroke="currentColor"
        strokeOpacity="0.45"
        strokeWidth="1.4"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function SketchDivider() {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 320 10"
      className="my-1 h-2.5 w-full text-[#E3E6DC]"
      preserveAspectRatio="none"
      fill="none"
    >
      <path
        d="M1 5.5C84 3.2 214 7.4 319 4.5"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeDasharray="6 5"
      />
    </svg>
  );
}
