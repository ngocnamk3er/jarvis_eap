import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Jarvis Engineering Platform — Agent-Native SDLC MVP",
  description: "Multi-agent engineering workspace with real SSH/Docker servers and customizable per-role MCPs.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen antialiased">{children}</body>
    </html>
  );
}
