"use client";

/**
 * The retry control on the cannot-reach page: asks the browser for the
 * page again. A reload is exactly the right retry for a page whose gate
 * could not reach the service, and it needs no router hook — the label is
 * the only thing rendered, and it comes from the dictionary.
 */

import { Button } from "@/components/ui/button";

export function RetryButton({ label }: { label: string }) {
  return (
    <Button variant="outline" onClick={() => window.location.reload()}>
      {label}
    </Button>
  );
}
