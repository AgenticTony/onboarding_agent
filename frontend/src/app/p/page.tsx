/**
 * The client shell's empty screen: the onboarding screens arrive with
 * WO-10; this order builds the shell they land in.
 */

import { getDictionary } from "@/i18n";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export default function ClientPage() {
  const t = getDictionary("en").shell;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t.clientTitle}</CardTitle>
        <CardDescription>{t.clientIntro}</CardDescription>
      </CardHeader>
      <CardContent />
    </Card>
  );
}
