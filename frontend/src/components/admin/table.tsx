"use client";

/**
 * The table primitive for the admin screens (WO-09): styled HTML table
 * elements, the shape shadcn/ui's Table takes (Radix publishes no table
 * primitive).
 *
 * The 360 px behaviour is in the classes: below the `sm` breakpoint the
 * table blocks, the header row hides, and every cell renders its column
 * name (the `label` prop) as a real prefix element — the structure the
 * stacked layout is built on and the contract tests assert. A real
 * element, not `::before` with `attr()`, keeps the primitive free of
 * arbitrary values (the WO-03 rule) and the name readable to assistive
 * technology.
 */

import * as React from "react";

import { cn } from "@/lib/utils/cn";

function Table({ className, ...props }: React.TableHTMLAttributes<HTMLTableElement>) {
  return (
    <table
      data-slot="table"
      className={cn("w-full caption-bottom text-sm max-sm:block", className)}
      {...props}
    />
  );
}

function TableHeader({ className, ...props }: React.HTMLAttributes<HTMLTableSectionElement>) {
  return <thead className={cn("[&_tr]:border-b max-sm:hidden", className)} {...props} />;
}

function TableBody({ className, ...props }: React.HTMLAttributes<HTMLTableSectionElement>) {
  return <tbody className={cn("[&_tr:last-child]:border-0", className)} {...props} />;
}

function TableRow({ className, ...props }: React.HTMLAttributes<HTMLTableRowElement>) {
  return (
    <tr
      className={cn(
        "border-b border-line transition-colors hover:bg-surface-muted/50",
        "max-sm:flex max-sm:flex-col max-sm:gap-1 max-sm:py-2",
        className,
      )}
      {...props}
    />
  );
}

function TableHead({ className, ...props }: React.ThHTMLAttributes<HTMLTableCellElement>) {
  return (
    <th
      className={cn(
        "h-10 px-2 text-left align-middle font-medium text-ink-muted",
        "max-sm:hidden",
        className,
      )}
      {...props}
    />
  );
}

function TableCell({ className, label, children, ...props }: React.TdHTMLAttributes<HTMLTableCellElement> & { label?: React.ReactNode }) {
  return (
    <td
      className={cn(
        "p-2 align-middle",
        // The stacked 360 px row: the cell's own column name, hidden once
        // the header row takes over at the `sm` breakpoint.
        "max-sm:block",
        className,
      )}
      {...props}
    >
      {label !== undefined ? (
        <span className="mr-2 font-medium text-ink-muted sm:hidden">{label}</span>
      ) : null}
      {children}
    </td>
  );
}

function TableCaption({ className, ...props }: React.HTMLAttributes<HTMLTableCaptionElement>) {
  return <caption className={cn("mt-4 text-sm text-ink-muted", className)} {...props} />;
}

export { Table, TableHeader, TableBody, TableHead, TableRow, TableCell, TableCaption };
