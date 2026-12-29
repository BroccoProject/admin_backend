-- Main database as it was at revision 7e3e6f42e1c5, for new local databases only.

-- The first migration is empty because the live tables already existed. See scripts/dev.py.

CREATE TYPE item_tag_enum AS ENUM ('bowl', 'pot', 'pan', 'cutlery', 'mixer', 'board', 'knife', 'other');

CREATE TYPE ingredient_action_enum AS ENUM ('add', 'blend', 'chop', 'grate', 'melt', 'mince', 'peel', 'slice');

CREATE TABLE categories (
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    title TEXT NOT NULL,
    subtitle TEXT,
    image_url TEXT,
    unlock_cost_stars INTEGER DEFAULT '0',
    category_area TEXT,
    category_type TEXT,
    total_nodes INTEGER DEFAULT '0',
    PRIMARY KEY (id)
);

CREATE TABLE chat_history (
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    thread_id TEXT NOT NULL,
    message JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_chat_history_thread_id ON chat_history (thread_id);

CREATE TABLE ingredients (
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    name TEXT NOT NULL,
    name_i18n JSONB DEFAULT '{}'::jsonb NOT NULL,
    default_unit TEXT,
    PRIMARY KEY (id),
    UNIQUE (name)
);

CREATE TABLE items (
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    name TEXT NOT NULL,
    name_i18n JSONB DEFAULT '{}'::jsonb NOT NULL,
    tag item_tag_enum NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (name)
);

CREATE TABLE profiles (
    id UUID NOT NULL,
    username TEXT,
    avatar_url TEXT,
    cooking_skill TEXT,
    max_cooking_time_minutes INTEGER,
    usage_frequency TEXT,
    eating_style TEXT,
    main_goal TEXT,
    gender TEXT,
    birth_date DATE,
    height_cm INTEGER,
    current_weight_kg REAL,
    target_weight_kg REAL,
    activity_level TEXT,
    stars_bank INTEGER DEFAULT '0',
    total_xp INTEGER DEFAULT '0',
    current_streak INTEGER DEFAULT '0',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc', now()) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc', now()) NOT NULL,
    PRIMARY KEY (id)
);

CREATE TABLE recipes (
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    title TEXT NOT NULL,
    title_i18n JSONB DEFAULT '{}'::jsonb NOT NULL,
    description TEXT,
    description_i18n JSONB DEFAULT '{}'::jsonb NOT NULL,
    image_url TEXT,
    difficulty_level TEXT,
    duration_minutes INTEGER,
    youtube_url TEXT,
    tags TEXT[],
    category TEXT,
    area TEXT,
    source_url TEXT,
    PRIMARY KEY (id)
);

CREATE TABLE recipe_ingredients (
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    recipe_id UUID NOT NULL,
    ingredient_id UUID NOT NULL,
    amount NUMERIC,
    unit TEXT,
    sort_order INTEGER DEFAULT '0' NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT recipe_ingredients_unique UNIQUE (recipe_id, ingredient_id),
    FOREIGN KEY(recipe_id) REFERENCES recipes (id) ON DELETE CASCADE,
    FOREIGN KEY(ingredient_id) REFERENCES ingredients (id)
);

CREATE TABLE recipe_steps (
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    recipe_id UUID NOT NULL,
    step_number INTEGER NOT NULL,
    instruction TEXT NOT NULL,
    instruction_i18n JSONB DEFAULT '{}'::jsonb NOT NULL,
    duration_seconds INTEGER,
    PRIMARY KEY (id),
    CONSTRAINT recipe_steps_unique UNIQUE (recipe_id, step_number),
    FOREIGN KEY(recipe_id) REFERENCES recipes (id) ON DELETE CASCADE
);

CREATE TABLE roadmap_nodes (
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    category_id UUID,
    recipe_id UUID,
    title TEXT NOT NULL,
    preview_image_url TEXT,
    map_column INTEGER NOT NULL,
    map_row INTEGER NOT NULL,
    prerequisite_ids UUID[] DEFAULT '{}'::uuid[],
    PRIMARY KEY (id),
    FOREIGN KEY(category_id) REFERENCES categories (id) ON DELETE CASCADE,
    FOREIGN KEY(recipe_id) REFERENCES recipes (id) ON DELETE RESTRICT
);

CREATE TABLE user_unlocked_categories (
    user_id UUID NOT NULL,
    category_id UUID NOT NULL,
    unlocked_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc', now()),
    completed_nodes_count INTEGER DEFAULT '0',
    PRIMARY KEY (user_id, category_id),
    FOREIGN KEY(user_id) REFERENCES profiles (id) ON DELETE CASCADE,
    FOREIGN KEY(category_id) REFERENCES categories (id) ON DELETE CASCADE
);

CREATE TABLE step_ingredients (
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    step_id UUID NOT NULL,
    ingredient_id UUID NOT NULL,
    amount NUMERIC,
    unit TEXT,
    actions ingredient_action_enum[] DEFAULT '{}'::ingredient_action_enum[],
    PRIMARY KEY (id),
    CONSTRAINT step_ingredients_unique UNIQUE (step_id, ingredient_id),
    FOREIGN KEY(step_id) REFERENCES recipe_steps (id) ON DELETE CASCADE,
    FOREIGN KEY(ingredient_id) REFERENCES ingredients (id)
);

CREATE TABLE step_items (
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    step_id UUID NOT NULL,
    item_id UUID NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT step_items_unique UNIQUE (step_id, item_id),
    FOREIGN KEY(step_id) REFERENCES recipe_steps (id) ON DELETE CASCADE,
    FOREIGN KEY(item_id) REFERENCES items (id)
);

CREATE TABLE user_completed_nodes (
    user_id UUID NOT NULL,
    node_id UUID NOT NULL,
    stars_earned INTEGER DEFAULT '1',
    completed_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc', now()),
    image_url TEXT,
    PRIMARY KEY (user_id, node_id),
    FOREIGN KEY(user_id) REFERENCES profiles (id) ON DELETE CASCADE,
    FOREIGN KEY(node_id) REFERENCES roadmap_nodes (id) ON DELETE CASCADE
);
