// Supabase persistence for Simulation Lab attempts. Everything goes through security definer RPCs:
// the server takes the user id from auth.uid(), never from the client.
// These RPCs are not in the generated Supabase types yet, so calls go through an untyped helper.
import type { PostgrestError } from '@supabase/supabase-js';

import { tr, type MessageKey } from '@/i18n';
import { supabase } from '@/integrations/supabase/client';

type RpcResult = { data: unknown; error: PostgrestError | null };
const rpc = supabase.rpc.bind(supabase) as unknown as (fn: string, args?: Record<string, unknown>) => PromiseLike<RpcResult>;

const MESSAGES: Record<string, MessageKey> = {
  NOT_AUTHENTICATED: 'lab.err.NOT_AUTHENTICATED',
  SIMULATION_NOT_FOUND: 'lab.err.SIMULATION_NOT_FOUND',
  INVALID_PAYLOAD: 'lab.err.INVALID_PAYLOAD',
  RATE_LIMITED: 'lab.err.RATE_LIMITED',
};

export class SimulationApiError extends Error {
  constructor(
    message: string,
    readonly code: string,
  ) {
    super(message);
    this.name = 'SimulationApiError';
  }
}

function fail(error: PostgrestError): never {
  const code = error.message in MESSAGES ? error.message : error.code || 'ERROR';
  throw new SimulationApiError(MESSAGES[code] ? tr(MESSAGES[code]) : tr('lab.err.default'), code);
}

export interface SaveAttemptInput {
  slug: string;
  version: number;
  params: unknown;
  outputs: unknown;
  hypothesis: string | null;
  checkAnswer: string | null;
  checkCorrect: boolean | null;
}

export async function saveSimulationAttempt(input: SaveAttemptInput): Promise<string> {
  const { data, error } = await rpc('save_simulation_attempt', {
    p_slug: input.slug,
    p_version: input.version,
    p_params: input.params,
    p_outputs: input.outputs,
    p_hypothesis: input.hypothesis,
    p_check_answer: input.checkAnswer,
    p_check_correct: input.checkCorrect,
  });
  if (error) fail(error);
  return data as string;
}

export interface SimulationStats {
  slug: string;
  attempts: number;
  last_at: string | null;
}

export async function mySimulationStats(): Promise<SimulationStats[]> {
  const { data, error } = await rpc('my_simulation_stats');
  if (error) fail(error);
  return (data as SimulationStats[] | null) ?? [];
}

export const simulationKeys = {
  stats: ['simulation-lab', 'stats'] as const,
};
