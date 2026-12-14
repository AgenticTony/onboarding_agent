/**
 * The admin shell's empty screen: this order builds the shell, not the
 * business screens (WO-09 brings them).
 */

import { getDictionary } from "@/i18n";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export default function AdminPage() {
  const t = getDictionary("en").shell;
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t.adminTitle}</CardTitle>
        <CardDescription>{t.adminIntro}</CardDescription>
      </CardHeader>
      <CardContent />
    </Card>
  );
}
