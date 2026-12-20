import type { DastLaunchOption, DastTarget } from "./queries";

const REPOSITORY_TRIGGER = "repository-trigger";

/**
 * Read the source-repository requirement from a full administrative target catalog entry.
 * Prepared launch options carry the backend-computed requirement directly.
 */
export function targetRequiresSourceRepository(target: DastTarget): boolean {
  return target.launch_requirements.includes(REPOSITORY_TRIGGER);
}

/** Name one binding for an operator; a sourceless target has no repository to append. */
export function dastBindingLabel(binding: DastLaunchOption): string {
  const name = binding.display_name;
  if (!binding.requires_source_repository) return name;
  return `${name} · ${binding.source_repo_key}`;
}
