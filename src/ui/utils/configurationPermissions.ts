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
        user: number;
        manager: number;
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
 * Owner and Manager/Admin can manage a configuration.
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

    return (
        (context.userLevel === context.UserLevelEnum.user &&
            owner === context.userName) ||
        context.userLevel >= context.UserLevelEnum.manager
    );
}

/**
 * Owner, Manager/Admin and members of a sharing project
 * can edit configuration contents.
 */
export function canEditConfiguration(
    doc: ConfigurationPermissionDocument | null | undefined,
    context: PermissionContext
): boolean {
    if (!doc) return false;

    if (canManageConfiguration(doc, context)) {
        return true;
    }

    // Only regular users can edit shared configurations.
    // Demo and guest accounts remain read-only.
    if (context.userLevel !== context.UserLevelEnum.user) {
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
