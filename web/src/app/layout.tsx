import "@fontsource/ibm-plex-sans/400.css";
import "@fontsource/ibm-plex-sans/500.css";
import "@fontsource/ibm-plex-sans/600.css";
import "./globals.css";
import { connection } from "next/server";
import { Providers } from "./providers";

// No title here: every page renders its own <title> (React puts it in <head>, also on the server). A root
// metadata title would sit in <head> first and win on a hard load (UI milestone I1).

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  await connection(); // render per request so the CSP nonce from proxy.ts reaches Next's inline scripts
  return (
    <html lang="en-GB">
      <body>
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
