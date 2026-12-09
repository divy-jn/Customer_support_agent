import { Inter, JetBrains_Mono } from "next/font/google";
import ThemeProvider from "./components/ThemeProvider";
import { themeBootstrap } from "./lib/theme";
import "./globals.css";

const inter = Inter({ subsets: ["latin"], weight: ["400", "500", "600"], display: "swap", variable: "--font-inter" });
const jetBrains = JetBrains_Mono({ subsets: ["latin"], weight: ["400", "500"], display: "swap", variable: "--font-jetbrains" });

export const metadata = {
  title: "Support Team — Multi-Agent Customer Support",
  description: "Customer support chat, agent workspace, and administration.",
};

export const viewport = {
  interactiveWidget: "resizes-content",
};

export default function RootLayout({ children }) {
  return (
    <html lang="en" data-theme="light" suppressHydrationWarning
      className={`h-full antialiased ${inter.variable} ${jetBrains.variable}`}>
      <head>
        <script dangerouslySetInnerHTML={{ __html: themeBootstrap }} />
      </head>
      <body className="min-h-full bg-[var(--bg-canvas)]">
        <ThemeProvider>{children}</ThemeProvider>
      </body>
    </html>
  );
}
