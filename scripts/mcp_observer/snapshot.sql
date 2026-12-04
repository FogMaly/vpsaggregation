BEGIN READ ONLY;
SET LOCAL statement_timeout = '5s';
SET LOCAL TIME ZONE 'UTC';

WITH providers(node_id) AS (
    VALUES ('fs-us-sad-33'), ('fs-us-sad-86'), ('fs-us-2c2g-15')
), targets(node_id) AS (
    SELECT node_id FROM providers
    UNION ALL SELECT 'fs-cn-synology-sa6400'
), nodes_view AS (
    SELECT n.node_id, n.status,
        n.last_heartbeat_at AT TIME ZONE 'UTC' AS last_heartbeat_at,
        d.provider_status, d.consumer_status,
        d.provider_verified_up, d.consumer_verified_up,
        d.server_received_at AT TIME ZONE 'UTC' AS data_plane_seen_at
    FROM public.nodes n JOIN targets t USING (node_id)
    LEFT JOIN public.node_data_plane_status d USING (node_id)
), replicas_view AS (
    SELECT i.provider_id, i.content_hash, i.status, f.size_bytes,
        i.expires_at AT TIME ZONE 'UTC' AS expires_at
    FROM providers ids
    CROSS JOIN LATERAL (
        SELECT r.provider_id, r.content_hash, r.status, r.expires_at
        FROM public.provider_inventory r WHERE r.provider_id = ids.node_id
        ORDER BY r.updated_at DESC LIMIT 200
    ) i
    JOIN public.file_manifests f USING (content_hash)
), transfers_view AS (
    SELECT p.plan_id, p.status, p.requested_length AS bytes_total,
        p.progress_bytes AS bytes_received, p.parallelism,
        p.updated_at AT TIME ZONE 'UTC' AS updated_at,
        result.success, result.full_hash_verified, result.avg_mbps,
        ARRAY(SELECT DISTINCT provider->>'provider_id'
            FROM jsonb_array_elements(p.selected_providers_json::jsonb) AS provider
            WHERE provider->>'provider_id' IN (SELECT node_id FROM providers)
            ORDER BY 1) AS provider_ids
    FROM public.download_plans p
    LEFT JOIN LATERAL (
        SELECT r.success, r.avg_mbps,
            (r.metadata_json::jsonb->'full_hash_verified') = 'true'::jsonb AS full_hash_verified
        FROM public.transfer_reports r
        WHERE r.plan_id=p.plan_id AND r.participant_id=p.consumer_id
        ORDER BY r.id DESC LIMIT 1
    ) result ON true
    WHERE p.consumer_id='fs-cn-synology-sa6400'
        AND EXISTS (SELECT 1 FROM jsonb_array_elements(p.selected_providers_json::jsonb) AS provider
            WHERE provider->>'provider_id' IN (SELECT node_id FROM providers))
        AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(p.selected_providers_json::jsonb) AS provider
            WHERE NOT EXISTS (SELECT 1 FROM providers a WHERE a.node_id=provider->>'provider_id'))
    ORDER BY p.id DESC LIMIT 30
)
SELECT json_build_object(
    'captured_at', statement_timestamp(),
    'nodes', COALESCE((SELECT json_agg(n ORDER BY n.node_id) FROM nodes_view n), '[]'::json),
    'replicas', COALESCE((SELECT json_agg(r) FROM replicas_view r), '[]'::json),
    'transfers', COALESCE((SELECT json_agg(t ORDER BY t.updated_at DESC) FROM transfers_view t), '[]'::json)
);
COMMIT;
