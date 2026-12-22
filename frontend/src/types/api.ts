// Types matching the FastAPI backend contract (app/schemas/*).

export type CampaignLanguage = 'arabic' | 'english' | 'both'
export type CampaignChannel = 'social' | 'email' | 'search' | 'website' | 'print'
export type BudgetCurrency = 'EGP' | 'USD'
export type OutputLanguage = 'arabic' | 'english'
export type ReviewStatus = 'draft' | 'approved' | 'rejected'
export type GenerationTone = 'informative' | 'encouraging' | 'formal'

export interface CampaignBudget {
  amount: string
  currency: BudgetCurrency
}

interface CampaignSummary {
  id: number
  title: string
  domain: string
  objective: string
  language: string
  status: string
  created_at: string
}

interface LegacyCampaign extends CampaignSummary {
  campaign_type?: null
}

export interface MarketingCampaign extends CampaignSummary {
  campaign_type: 'marketing'
  business_name: string | null
  offer_summary: string | null
  target_audience: string | null
  budget: CampaignBudget | null
  channels: CampaignChannel[] | null
  brief: string | null
}

export type Campaign = LegacyCampaign | MarketingCampaign

interface CampaignFields {
  title: string
  objective: string
  language?: CampaignLanguage
}

interface MarketingCampaignFields {
  business_name: string
  offer_summary: string
  target_audience: string
  budget?: CampaignBudget | null
  channels?: CampaignChannel[] | null
  brief?: string | null
}

export type CampaignCreate = CampaignFields & (
  | { campaign_type?: null; domain?: string }
  | ({ campaign_type: 'marketing' } & MarketingCampaignFields)
)

export type CampaignUpdate = Partial<CampaignFields & MarketingCampaignFields>

export interface TextPackage {
  headline: string
  slogan: string
  awareness_message: string
  social_caption: string
  call_to_action: string
}

export interface SourceReference {
  id: string
  topic: string
  title: string
  publisher: string
  url: string
  section: string
  checked_on: string
  facts: string[]
  catalogue_version?: string
  scope?: string
  usage?: string
}

export interface GeneratedContent {
  id: number
  campaign_id: number
  generation_id: string
  language: OutputLanguage
  content_type: string
  review_status: ReviewStatus
  content: TextPackage & Partial<Record<
    'strategy' | 'target_audience' | 'objectives' | 'image_prompt' | 'video_script', string
  >>
  provider: string
  model: string
  prompt_version: string
  input_snapshot: Record<string, unknown>
  source_references: SourceReference[]
  created_at: string
}

export interface SavedTextGeneration {
  campaign_id: number
  contents: GeneratedContent[]
}

export interface TextGenerationRequest {
  audience?: string
  tone?: GenerationTone
}

export interface ContentUpdate {
  content?: Partial<TextPackage>
  review_status?: ReviewStatus
}

export interface Session {
  user: { id: string; email: string; email_verified_at: string | null }
  csrf_token: string
  idle_expires_at: string
  absolute_expires_at: string
  server_time: string
}

export type MembershipRole = 'owner' | 'editor' | 'viewer'

export interface Business {
  id: string
  display_name: string
  description: string | null
  website_url: string | null
  default_locale: string | null
  created_at: string
  updated_at: string
  role: MembershipRole
}

export type AccountRequest = 'register' | 'verification/request' | 'password-reset/request'
export type AccountConfirmation = 'verification/confirm' | 'password-reset/confirm'
export type CreativeLocale = 'en' | 'ar-EG'
export type CreativeRatio = '1:1' | '9:16' | '16:9'
export type CreativeState = 'queued' | 'running' | 'completed' | 'failed' | 'canceled' | 'ambiguous'
export type CreativeDecision = 'approved' | 'rejected'
export type CreativeReviewDecision = CreativeDecision | 'changes_requested'
export interface CreativePlanInput {
  theme: 'blue' | 'amber'
  arabic_copy?: { headline: string; description: string }
  english_video_copy?: { headline: string; description: string }
}
export interface CreativePlan {
  id: string
  revision: number
  theme: CreativePlanInput['theme']
  arabic_copy_source: 'approved' | 'editor' | null
  video_enabled: boolean
  simulated_image_enabled?: boolean
  english_video_copy_available: boolean
}
export interface CreativeJobInput {
  plan_id: string
  locale: CreativeLocale
  ratio: CreativeRatio
  input_asset_id?: string
  duration_seconds?: number
  revision_request_id?: string
}
export interface CreativeJob extends Omit<CreativeJobInput, 'input_asset_id' | 'duration_seconds'> {
  id: string
  simulated_image?: boolean
  state: CreativeState
  error_code: string | null
  duration_seconds: number | null
}
export interface CreativeAsset {
  id: string
  kind: 'generated' | 'upload'
  mime_type: 'image/png' | 'video/mp4'
  width: number
  height: number
  duration_ms: number | null
  fps: number | null
  video_reference: boolean
}
export interface CreativeVariant {
  id: string
  simulated_image?: boolean
  job_id: string
  asset_id: string
  review_status: CreativeDecision | 'draft'
  review_version: number
  locale: CreativeLocale
  ratio: CreativeRatio
  created_at: string
  plan_id: string
  plan_revision: number | null
  mime_type: CreativeAsset['mime_type'] | null
  width: number
  height: number
  duration_seconds: number | null
  duration_ms: number | null
  media_available: boolean
  revision_request_id: string | null
  source_variant_id: string | null
}
type CreativeVariantIdentity = Pick<CreativeVariant,
  'id' | 'job_id' | 'asset_id' | 'review_status' | 'review_version' | 'locale' | 'ratio' | 'created_at'>
export type CreativeVariantListing = CreativeVariantIdentity & Partial<CreativeVariant>
export interface CreativeScene {
  number: number
  start_ms: number
  duration_ms: number
  theme: CreativePlan['theme']
  headline: string
  caption: string
  reference_asset_id: string | null
  reference_available: boolean
}
export interface CreativeVariantDetail extends CreativeVariant {
  headline: string | null
  caption: string | null
  theme: CreativePlan['theme']
  scenes: CreativeScene[]
}
export interface CreativeComparison {
  left: CreativeVariantDetail
  right: CreativeVariantDetail
  changes: string[]
}
export interface CreativeReviewEvent {
  id: string
  variant_id: string
  actor_id: string
  version: number
  decision: CreativeReviewDecision
  reason: string | null
  historical: boolean
  created_at: string
}
