import { ShieldOff } from "lucide-react";
import { Link } from "react-router-dom";

import { Card, EmptyState } from "@/components/ui/primitives";

export default function NotFoundPage() {
  return (
    <Card className="mx-auto max-w-lg">
      <EmptyState
        icon={ShieldOff}
        title="Page not found"
        hint="This route does not exist. The dashboard sections live in the sidebar."
        action={
          <Link to="/overview" className="btn-primary mt-1 text-xs">
            Back to Overview
          </Link>
        }
      />
    </Card>
  );
}
