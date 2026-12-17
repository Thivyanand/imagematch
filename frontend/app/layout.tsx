import "./globals.css";
import type { Metadata } from "next";
import { AuthProvider } from "../lib/auth";
export const metadata: Metadata = { title: "ImageMatch — See how close two images really are", description: "An explainable image similarity comparison event platform." };
export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) { return <html lang="en"><body><AuthProvider>{children}</AuthProvider></body></html>; }
