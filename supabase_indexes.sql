-- Gelivy sürət indeksləri (Supabase SQL Editor-də 1 dəfə işlədin)
CREATE INDEX IF NOT EXISTS idx_users_shop_slug ON public.users (shop_slug);
CREATE INDEX IF NOT EXISTS idx_users_phone ON public.users (phone);
CREATE INDEX IF NOT EXISTS idx_users_instagram_id ON public.users (instagram_id) WHERE instagram_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_users_facebook_id ON public.users (facebook_id) WHERE facebook_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_users_tiktok_id ON public.users (tiktok_id) WHERE tiktok_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_users_youtube_id ON public.users (youtube_id) WHERE youtube_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_products_user_id_desc ON public.products (user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_messages_user_id_desc ON public.messages (user_id, id DESC);

CREATE INDEX IF NOT EXISTS idx_social_messages_event_id ON public.social_messages (event_id) WHERE event_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_social_messages_seller_created ON public.social_messages (seller_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_social_messages_comment ON public.social_messages (seller_id, platform, comment_id, status);
CREATE INDEX IF NOT EXISTS idx_social_messages_dm_chat ON public.social_messages (seller_id, platform, sender_id, reply_channel, status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_orders_seller_created ON public.orders (seller_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_seller_notifications_unread ON public.seller_notifications (seller_id, is_read) WHERE is_read = false;
CREATE INDEX IF NOT EXISTS idx_seller_notifications_seller_created ON public.seller_notifications (seller_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_comment_triggers_lookup ON public.comment_triggers (seller_id, platform, is_active) WHERE is_active = true;
CREATE INDEX IF NOT EXISTS idx_usage_counters_lookup ON public.usage_counters (user_id, kind, period);
