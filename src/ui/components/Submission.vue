<template>
    <v-dialog max-width="600px" v-model="dialog">
        <template v-slot:activator="{ props: activatorProps }">
            <slot :activator="activatorProps"></slot>
        </template>
        <template v-slot:default="{ isActive }">
            <v-card>
                <v-card-title> Start Benchmark </v-card-title>
                <v-card-text>
                    <v-form
                        lazy-validation
                        ref="submit_form"
                        v-model="formValid"
                    >
                        <div>
                            <v-text-field
                                label="Benchmark Name"
                                class="mb-2"
                                v-model="form.name"
                                :rules="[vNotEmpty]"
                            ></v-text-field>
                            <div class="d-flex align-top">
                                <v-autocomplete
                                    :items="configurationItems"
                                    label="Configuration"
                                    v-model="form.configId"
                                    :rules="[vNotEmpty]"
                                    class="mb-2"
                                    no-data-text="No configurations found"
                                >
                                    <template v-slot:item="{ props, item }">
                                        <v-list-item
                                            v-bind="props"
                                            append-icon="$cogs"
                                            :title="item?.raw?.title"
                                            :subtitle="item?.raw?.subtitle"
                                            :value="item?.raw?.value"
                                        >
                                            <template #prepend>
                                                <v-icon
                                                    :icon="
                                                        item?.raw?.isShared
                                                            ? '$share'
                                                            : '$textBox'
                                                    "
                                                    :title="
                                                        item?.raw?.isShared
                                                            ? 'Shared configuration'
                                                            : 'My configuration'
                                                    "
                                                    color="primary-light"
                                                    size="small"
                                                ></v-icon>
                                            </template>
                                        </v-list-item>
                                    </template>
                                    <template v-slot:selection="{ item }">
                                        <v-icon
                                            :icon="
                                                item?.raw?.isShared
                                                    ? '$share'
                                                    : '$textBox'
                                            "
                                            color="primary-light"
                                            size="small"
                                            class="mr-2"
                                        ></v-icon>

                                        <span>{{ item?.raw?.title }}</span>
                                    </template>
                                </v-autocomplete>
                                <v-menu
                                    :close-on-content-click="false"
                                    width="600"
                                    location="bottom"
                                >
                                    <template v-slot:activator="{ props }">
                                        <v-btn
                                            v-bind="props"
                                            class="ml-5 mt-1"
                                            color="primary-light"
                                            icon="$currency"
                                            size="small"
                                            variant="text"
                                            title="Modify Job Variables"
                                            :disabled="!form.configId"
                                        >
                                        </v-btn>
                                    </template>
                                    <v-card>
                                        <v-card-title
                                            >Job Variables</v-card-title
                                        >
                                        <v-card-text>
                                            <p
                                                class="text-medium-emphasis text-caption font-italic"
                                            >
                                                You can overwrite variables for
                                                the selected configuration.
                                                These changes will not be
                                                persisted and only apply to the
                                                current benchmark run.
                                            </p>
                                            <JobVariables
                                                v-if="form.configId"
                                                v-model="
                                                    variableForm[form.configId]
                                                "
                                            ></JobVariables>
                                        </v-card-text>
                                    </v-card>
                                </v-menu>
                            </div>
                            <div class="d-flex align-top">
                                <v-autocomplete
                                    v-show="projects.length"
                                    :items="projects"
                                    v-model="form.sharedProjects"
                                    chips
                                    closable-chips
                                    multiple
                                    item-title="name"
                                    item-value="_id"
                                    label="Share with Project (optional)"
                                >
                                </v-autocomplete>
                                <v-tooltip
                                    v-if="projects.length"
                                    location="bottom"
                                >
                                    <template v-slot:activator="{ props }">
                                        <v-icon
                                            color="primary-light"
                                            v-bind="props"
                                            class="ml-5 mt-1"
                                            style="width: 40px"
                                            icon="$information"
                                        >
                                        </v-icon>
                                    </template>
                                    <span>{{ shareExplanation }}</span>
                                </v-tooltip>
                            </div>
                        </div>
                    </v-form>
                </v-card-text>
                <v-card-actions>
                    <v-spacer></v-spacer>
                    <v-btn
                        color="font-light"
                        variant="text"
                        @click="isActive.value = false"
                    >
                        Cancel
                    </v-btn>
                    <v-btn
                        color="primary-light"
                        variant="text"
                        type="button"
                        @click="submit"
                        :loading="isSubmitting"
                        :disabled="!formValid || isSubmitting"
                    >
                        Submit
                    </v-btn>
                </v-card-actions>
            </v-card>
        </template>
    </v-dialog>
</template>
<script lang="ts" setup>
import { buildConfigurationFolderPathMap } from "~/composables/useConfigurationFolderPaths";

const shareExplanation =
    "Shared benchmarks are visible to all other members of the selected project";

const { $api, $authStore, $store, $snackbar } = useNuxtApp();

const { vNotEmpty } = useFormValidation();

const projects = computed(() => $authStore.user?.projects || []);

const projectNamesById = computed(
    () =>
        new Map<string, string>(
            projects.value.map(
                (project) =>
                    [String(project._id), String(project.name)] as const
            )
        )
);

const dialog = ref(false);

const form = reactive({
    name: "",
    configId: null,
    sharedProjects: []
});

const { data: configurations } = await useAsyncData(
    `configurations-${$authStore.user?.user_name}`,
    () => $api.configurations.get(),
    {
        lazy: true,
        transform: (v) => v?.data || []
    }
);

const { data: folderTree } = await useAsyncData(
    `submission-configuration-folders-${$authStore.user?.user_name}`,
    () => $api.configurationFolders.get(),
    {
        lazy: true,
        transform: (v) => v?.data || []
    }
);

const folderPathById = computed(() =>
    buildConfigurationFolderPathMap(
        folderTree.value || [],
        $authStore.user?.user_name || ""
    )
);

const configurationItems = computed(() => {
    if (!configurations.value) return [];

    const items = Object.values(configurations.value).map((x) => {
        const owner = x.misc?.owner;
        const isShared = !!owner && owner !== $authStore.user?.user_name;

        const folderId = String(x.configuration?.folderId || "");
        const folderPath = folderId
            ? folderPathById.value.get(folderId)
            : undefined;

        // Normalize shared project references.
        const sharedProjectIds = (x.configuration?.sharedProjects || [])
            .map((projectRef: unknown) => {
                if (typeof projectRef === "string") {
                    return projectRef;
                }

                if (
                    projectRef &&
                    typeof projectRef === "object" &&
                    "_id" in projectRef
                ) {
                    return String(projectRef._id);
                }

                return "";
            })
            .filter((projectId) => projectId.length > 0);

        // Resolve project names.
        const sharedProjectNames = [
            ...new Set(
                sharedProjectIds
                    .map((projectId) => projectNamesById.value.get(projectId))
                    .filter((name): name is string => !!name)
            )
        ];

        // Only show a project label if the configuration
        // actually references shared projects.
        const projectLabel = sharedProjectIds.length
            ? sharedProjectNames.length
                ? `Project: ${sharedProjectNames.join(", ")}`
                : "Project unavailable"
            : undefined;

        const subtitle = isShared
            ? [
                  folderPath || `Shared by ${owner || "another user"}`,
                  projectLabel
              ]
                  .filter((part): part is string => !!part)
                  .join(" · ")
            : folderPath;

        return {
            title: x.configuration.configurationName,
            subtitle,
            value: x._id,
            isShared
        };
    });

    // Own configurations first, shared configurations afterwards.
    // Sort each group alphabetically by configuration name.
    return items.sort((a, b) => {
        if (a.isShared !== b.isShared) {
            return a.isShared ? 1 : -1;
        }

        return a.title.localeCompare(b.title, undefined, {
            sensitivity: "base"
        });
    });
});

const configurationsById = computed(() =>
    Object.fromEntries(
        (configurations.value || []).map((x) => [x._id, x.configuration])
    )
);

const variableForm = ref({});

watch(
    () => form.configId,
    (v) => {
        if (!v) return;
        if (!variableForm.value[v])
            variableForm.value[v] = configurationsById.value[v].variables;
    }
);

const formValid = ref(false);
const isSubmitting = ref(false);

const emit = defineEmits<{
    (e: "submit"): void;
}>();

const submit = async () => {
    // Prevent unauthorized or duplicate submissions.
    if (
        $authStore.userLevel === $authStore.UserLevelEnum.guest ||
        $authStore.userLevel === $authStore.UserLevelEnum.admin ||
        isSubmitting.value
    )
        return;

    if ($store.demo) {
        $snackbar.show($store.demoMessage);
        dialog.value = false;
        return;
    }

    // check of form.name and form.configId for ts
    if (!formValid.value || !form.name || !form.configId) return;

    isSubmitting.value = true;

    try {
        const businessVars = Array.isArray(variableForm.value[form.configId])
            ? variableForm.value[form.configId].map((v: any) => ({
                  key: v.key,
                  values: v.values,
                  selected: v.selected,
                  input: v.input
              }))
            : [];

        await $api.benchmarks.submit({
            name: form.name,
            configId: form.configId,
            sharedProjects: form.sharedProjects,
            variables: businessVars
        });

        if (!$store.error) {
            $snackbar.show(
                "Benchmark submitted - it may take a few seconds until the benchmark is displayed"
            );

            emit("submit");
            dialog.value = false;
        }
    } finally {
        isSubmitting.value = false;
    }
};
</script>
