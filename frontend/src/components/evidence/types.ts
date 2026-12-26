import type {
  OpenResponse,
  OutlineItem,
  SearchResultItem,
  WarningOut,
} from "../../types/api";

export interface ResultListProps {
  results: SearchResultItem[];
  selectedUrl: string | null;
  onSelectResult: (result: SearchResultItem) => void;
  isInspecting?: boolean;
}

export interface InspectionPanelProps {
  selectedResult: SearchResultItem | null;
  outline: OutlineItem[];
  warnings: WarningOut[];
  selectedSliceId: string | null;
  isLoading: boolean;
  error: string | null;
  onSelectSlice: (item: OutlineItem) => void;
  onRetry?: () => void;
}

export interface SliceViewerProps {
  slice: OpenResponse | null;
  sliceTitle?: string;
  sourceUrl?: string;
  isLoading: boolean;
  error: string | null;
  onRetry?: () => void;
}
