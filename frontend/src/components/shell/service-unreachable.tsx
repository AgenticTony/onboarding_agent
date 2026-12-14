/**
 * The cannot-reach page: the service behind the portal could not be
 * asked. It says so, and it never claims anything about access. The
 * honest actions here are to wait and try again — not sign-out, which
 * would imply the session is the problem.
 */

import { getDictionary } from "@/i18n";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { RetryButton } from "./retry-button";

export function ServiceUnreachable() {
  const t = getDictionary("en").shell;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t.unreachableTitle}</CardTitle>
        <CardDescription>{t.unreachableBody}</CardDescription>
      </CardHeader>
      <CardContent>
        <RetryButton label={t.unreachableRetry} />
      </CardContent>
    </Card>
  );
}
