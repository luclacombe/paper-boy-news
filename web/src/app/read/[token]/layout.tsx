import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Paper Boy News — Private Edition",
  description: "Private morning newspaper edition.",
  robots: {
    index: false,
    follow: false,
    nocache: true,
    googleBot: {
      index: false,
      follow: false,
      noimageindex: true,
    },
  },
};

export default function PrivateReaderLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return <>{children}</>;
}
