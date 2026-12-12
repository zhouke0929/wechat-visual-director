import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import AppShell from "@/app-shell";
import { SoftwareUpdateProvider } from "@/components/software-update";
import "@/app/globals.css";
import "@/app/media-review.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <SoftwareUpdateProvider><AppShell /></SoftwareUpdateProvider>
  </StrictMode>,
);
