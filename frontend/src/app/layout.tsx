import type { Metadata } from "next";

import { getDictionary } from "@/i18n";

import "./globals.css";

const dict = getDictionary("en");

export const metadata: Metadata = {
  title: dict.home.metaTitle,
  description: dict.home.metaDescription,
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="h-full antialiased">
      <body className="min-h-full bg-surface font-sans text-ink">{children}</body>
    </html>
  );
}
