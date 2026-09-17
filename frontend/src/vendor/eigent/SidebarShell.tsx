// ========= Copyright 2025-2026 @ Eigent.ai All Rights Reserved. =========
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.
// ========= Copyright 2025-2026 @ Eigent.ai All Rights Reserved. =========

// Modified 2026-09-14 for the local Research Workspace.
// Replaced Tailwind/cn classes with scoped CSS; retained the composable rail structure.
import type { ReactNode } from 'react'

export interface SidebarShellProps {
  children: ReactNode
  className?: string
  ariaLabel?: string
}

export function SidebarShell({ children, className = '', ariaLabel }: SidebarShellProps) {
  return <aside aria-label={ariaLabel} className={`eigent-sidebar-shell ${className}`}>
    <div className="eigent-sidebar-inner">{children}</div>
  </aside>
}
