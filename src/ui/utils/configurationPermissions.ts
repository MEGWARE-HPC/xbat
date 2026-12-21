type ConfigurationPermissionDocument = {
    misc?: {
        owner?: string;
    };
    configuration?: {
        sharedProjects?: unknown[];
    };
};

type PermissionContext = {
    userName: string;
    userLevel: number;
    UserLevelEnum: {
        guest: number;
        user: number;
        demo: number;
        manager: number;
        admin: number;
    };
    userProjects?: Array<{
        _id?: unknown;
    }>;
};

export function normalizeProjectId(value: unknown): string {
    if (value && typeof value === "object" && "_id" in value) {
        const id = (value as { _id?: unknown })._id;

        return id == null ? "" : String(id);
    }

    return value == null ? "" : String(value);
}

/**
 * Regular users can manage their own configurations.
 * Managers and admins can manage all configurations.
 *
 * Demo and guest accounts cannot manage configurations.
 *
 * Management includes:
 * - Delete
 * - Move
 * - Share
 * - Rename folders/configurations
 */
export function canManageConfiguration(
    doc: ConfigurationPermissionDocument | null | undefined,
    context: PermissionContext
): boolean {
    if (!doc) return false;

    const owner = doc.misc?.owner;

    const isRegularUser = context.userLevel === context.UserLevelEnum.user;

    const isPrivileged = context.userLevel >= context.UserLevelEnum.manager;

    return (
        isPrivileged || (isRegularUser && !!owner && owner === context.userName)
    );
}

/**
 * Regular users can edit their own configurations and
 * configurations shared with their projects.
 *
 * Demo users can interactively edit their own configurations
 * and configurations shared with accessible projects.
 * These changes cannot be persisted.
 *
 * Managers and admins can edit all configurations.
 * Guest accounts remain read-only.
 */
export function canEditConfiguration(
    doc: ConfigurationPermissionDocument | null | undefined,
    context: PermissionContext
): boolean {
    if (!doc) return false;

    if (canManageConfiguration(doc, context)) {
        return true;
    }

    const isDemo = context.userLevel === context.UserLevelEnum.demo;

    const isRegularUser = context.userLevel === context.UserLevelEnum.user;

    const owner = doc.misc?.owner;

    if (isDemo && !!owner && owner === context.userName) {
        return true;
    }

    if (!isRegularUser && !isDemo) {
        return false;
    }

    const sharedProjects = Array.isArray(doc.configuration?.sharedProjects)
        ? doc.configuration.sharedProjects
        : [];

    const sharedProjectIds = new Set(
        sharedProjects.map(normalizeProjectId).filter(Boolean)
    );

    return (context.userProjects || []).some((project) =>
        sharedProjectIds.has(normalizeProjectId(project._id))
    );
}
