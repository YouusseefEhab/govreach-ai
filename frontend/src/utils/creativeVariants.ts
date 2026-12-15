import type { CreativeAsset, CreativeJob, CreativePlan, CreativeVariant, CreativeVariantListing } from '../types/api'

function validRevision(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
}

export function formatPlanRevision(revision: unknown, number: Intl.NumberFormat, unavailable: string) {
  return validRevision(revision) ? number.format(revision) : unavailable
}

export function supportsCreativeReview(variant: CreativeVariantListing) {
  return typeof variant.media_available === 'boolean' && Object.hasOwn(variant, 'plan_revision')
}

export function resolveCreativeVariants(
  variants: CreativeVariantListing[], assets: ReadonlyMap<string, CreativeAsset>, jobs: CreativeJob[], plans: CreativePlan[],
): CreativeVariant[] {
  const jobById = new Map(jobs.map((job) => [job.id, job]))
  const planById = new Map(plans.map((plan) => [plan.id, plan]))
  return variants.map((variant) => {
    const asset = assets.get(variant.asset_id)
    const job = jobById.get(variant.job_id)
    const planId = variant.plan_id ?? job?.plan_id ?? ''
    const revision = planById.get(planId)?.revision
    return {
      ...variant,
      simulated_image: variant.simulated_image ?? job?.simulated_image ?? false,
      plan_id: planId,
      plan_revision: validRevision(variant.plan_revision) ? variant.plan_revision : validRevision(revision) ? revision : null,
      mime_type: variant.mime_type ?? asset?.mime_type ?? null,
      width: variant.width ?? asset?.width ?? 0,
      height: variant.height ?? asset?.height ?? 0,
      duration_seconds: variant.duration_seconds === undefined ? job?.duration_seconds ?? null : variant.duration_seconds,
      duration_ms: variant.duration_ms === undefined ? asset?.duration_ms ?? null : variant.duration_ms,
      // The legacy list delegates availability to the scoped assets endpoint.
      // A current server's explicit denial must win over a stale assets response.
      media_available: variant.media_available === undefined ? asset !== undefined : variant.media_available === true,
      revision_request_id: variant.revision_request_id ?? null,
      source_variant_id: variant.source_variant_id ?? null,
    }
  })
}
