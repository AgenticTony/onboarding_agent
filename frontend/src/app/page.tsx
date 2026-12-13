import { Info } from "lucide-react";

import { getDictionary } from "@/i18n";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";

export default function HomePage() {
  const t = getDictionary("en");
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-8 px-6 py-16">
      <h1 className="text-display text-ink">{t.home.title}</h1>
      <p className="text-ink-muted">{t.home.intro}</p>
      <Card>
        <CardHeader>
          <CardTitle>{t.home.statusTitle}</CardTitle>
          <CardDescription>{t.home.statusLabel}</CardDescription>
        </CardHeader>
        <CardContent className="text-sm text-ink-muted">{t.home.statusText}</CardContent>
      </Card>
      <Alert>
        <Info aria-hidden="true" />
        <AlertTitle>{t.home.statusLabel}</AlertTitle>
        <AlertDescription>{t.home.note}</AlertDescription>
      </Alert>
      <div className="flex gap-3">
        <Button>{t.home.primaryAction}</Button>
        <Button variant="outline">{t.home.secondaryAction}</Button>
      </div>
    </main>
  );
}
