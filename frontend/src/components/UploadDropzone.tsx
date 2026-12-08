"use client";

import { useRef, useState } from "react";
import { UploadCloud } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { uploadDocuments, ApiError } from "@/lib/api";
import { ACCEPTED_EXTENSIONS, MAX_UPLOAD_FILES, MAX_UPLOAD_FILE_MB } from "@/lib/constants";

interface UploadDropzoneProps {
  onUploaded: (batchId: string) => void;
}

// Decision D5 (M11 plan): instant feedback only for an obviously-wrong
// file -- the real gatekeeper (backend/app/services/ingest.py) is always
// the authority on size/type/zip-bomb/page-count, regardless of what
// this check decides.
function findObviouslyInvalidFile(files: File[]): string | null {
  for (const file of files) {
    const sizeMb = file.size / (1024 * 1024);
    if (sizeMb > MAX_UPLOAD_FILE_MB) {
      return `${file.name} is ${sizeMb.toFixed(0)}MB, over the ${MAX_UPLOAD_FILE_MB}MB limit`;
    }
    const hasKnownExtension = ACCEPTED_EXTENSIONS.some((ext) =>
      file.name.toLowerCase().endsWith(ext),
    );
    if (!hasKnownExtension) {
      return `${file.name} has an unrecognized file type`;
    }
  }
  return null;
}

export function UploadDropzone({ onUploaded }: UploadDropzoneProps) {
  const [isDragging, setIsDragging] = useState(false);
  const [isUploading, setIsUploading] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  async function handleFiles(fileList: FileList | null) {
    if (!fileList || fileList.length === 0) return;
    const files = Array.from(fileList);

    if (files.length > MAX_UPLOAD_FILES) {
      toast.error(`Select at most ${MAX_UPLOAD_FILES} files at once`);
      return;
    }
    const invalidReason = findObviouslyInvalidFile(files);
    if (invalidReason) {
      toast.error(invalidReason);
      return;
    }

    setIsUploading(true);
    try {
      const response = await uploadDocuments(files);
      const accepted = response.results.filter((r) => r.status === "QUEUED");
      const rejected = response.results.filter((r) => r.status !== "QUEUED");

      if (accepted.length > 0) {
        toast.success(`${accepted.length} file(s) queued for processing`);
      }
      for (const result of rejected) {
        toast.warning(`${result.filename}: ${result.error_reason ?? result.status}`);
      }
      onUploaded(response.batch_id);
    } catch (err) {
      const message = err instanceof ApiError ? err.message : "Upload failed";
      toast.error(message);
    } finally {
      setIsUploading(false);
    }
  }

  return (
    <div
      className={`flex flex-col items-center justify-center gap-3 rounded-3xl border-2 border-dashed p-10 text-center transition-colors ${
        isDragging ? "border-secondary bg-secondary/5" : "border-border"
      }`}
      onDragOver={(e) => {
        e.preventDefault();
        setIsDragging(true);
      }}
      onDragLeave={() => setIsDragging(false)}
      onDrop={(e) => {
        e.preventDefault();
        setIsDragging(false);
        void handleFiles(e.dataTransfer.files);
      }}
    >
      <UploadCloud className="size-8 text-muted-foreground" />
      <p className="text-sm text-muted-foreground">
        Drag and drop invoices here, or
        <Button
          variant="link"
          className="px-1"
          disabled={isUploading}
          onClick={() => inputRef.current?.click()}
        >
          browse files
        </Button>
      </p>
      <p className="text-xs text-muted-foreground">
        PDF, image, or spreadsheet files, up to {MAX_UPLOAD_FILE_MB}MB each
      </p>
      <input
        ref={inputRef}
        type="file"
        multiple
        className="hidden"
        onChange={(e) => void handleFiles(e.target.files)}
        disabled={isUploading}
      />
    </div>
  );
}
