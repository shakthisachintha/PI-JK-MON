"use client";

import { EventsTable } from "@/components/EventsTable";
import { Rules } from "@/components/Rules";
import { PageMain } from "@/components/ui";

export default function RulesPage() {
  return (
    <PageMain>
      <Rules />
      <EventsTable limit={30} />
    </PageMain>
  );
}
