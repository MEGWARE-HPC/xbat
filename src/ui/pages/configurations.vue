<template>
    <div>
        <v-container fluid :aria-busy="saving">
            <v-progress-linear
                v-if="saving"
                indeterminate
                color="primary"
                aria-label="Saving configuration"
            />
            <div class="page-layout" :inert="saving">
                <div class="left">
                    <ConfigurationSidebar
                        :configuration-cache="configurationCache"
                        :folder-tree="folderTree"
                        :selected-id="state.currentEdit"
                        :user="$authStore.user"
                        :user-level="$authStore.userLevel"
                        :UserLevelEnum="$authStore.UserLevelEnum"
                        @select="(id) => (state.selectedEdit = [id])"
                        @select-folder="
                            (fid) => {
                                selectedFolderId = fid;
                                state.selectedEdit = [];
                            }
                        "
                        @duplicate="addConfig"
                        @delete="(id) => setAction('delete', id)"
                    />
                </div>
                <div class="right">
                    <ConfigurationEditor
                        v-if="state.currentEdit"
                        ref="editorRef"
                        :form="form"
                        :can-edit="canEditCurrent"
                        :can-manage="canManageCurrent"
                        :validity="validity"
                        :current-edit="state.currentEdit"
                        :current-edit-not-yet-saved="currentEditNotYetSaved"
                        :settings-expanded="settingsExpandedCookie"
                        @update:settingsExpanded="
                            settingsExpandedCookie = $event
                        "
                        :vNotEmpty="vNotEmpty"
                        :vNumber="vNumber"
                        :vInteger="vInteger"
                        :projects="$authStore.user.projects"
                        :folder-path="editorFolderPath"
                        :partitions="partitions"
                        :partition-tree="partitionTree"
                        :variable-count="variableCount"
                        :variant-tab="state.variantTab"
                        @update:variantTab="state.variantTab = $event"
                        @add-variant="addVariant"
                        @remove-variant="removeVariant"
                        @save="save"
                        @close="requestCloseEditor"
                        @open-folder-picker="openFolderPicker"
                    />
                    <FolderBrowser
                        v-else-if="selectedFolderNode"
                        :folder="selectedFolderNode"
                        :configs="selectedFolderConfigs"
                        :user-level="$authStore.userLevel"
                        :UserLevelEnum="$authStore.UserLevelEnum"
                        :my-root-id="
                            myHomeNode?.id ? String(myHomeNode.id) : ''
                        "
                        :user-name="$authStore.user.user_name"
                        :projects="$authStore.user.projects"
                        v-model:selected="folderSelect"
                        @duplicate="addConfig"
                        @refresh="refreshAll"
                        @create-config="addConfig"
                        @open-folder="
                            (fid) => {
                                selectedFolderId = fid;
                                folderSelect = [];
                            }
                        "
                        @open-config="
                            (cid) => {
                                selectedFolderId = null;
                                state.selectedEdit = [cid];
                                folderSelect = [];
                            }
                        "
                    />
                    <v-main
                        v-else
                        class="empty"
                        style="--v-layout-bottom: 0; --v-layout-top: 0px"
                    >
                        Select a configuration to edit, or a folder to browse.
                    </v-main>
                </div>
            </div>
        </v-container>
        <v-dialog v-model="state.showActionDialog" max-width="600px">
            <v-card>
                <v-card-title class="text-capitalize">
                    {{ state.action }}
                </v-card-title>
                <v-card-text>
                    <div v-if="state.action == 'delete'">
                        Do you really want to
                        <span class="font-weight-bold">{{ state.action }}</span>
                        the configuration '<span class="font-weight-bold">{{
                            state.actionTargetName
                        }}</span
                        >'?
                    </div>
                </v-card-text>
                <v-card-actions>
                    <v-spacer></v-spacer>
                    <v-btn
                        color="grey"
                        text
                        @click="state.showActionDialog = false"
                    >
                        Cancel
                    </v-btn>
                    <v-btn
                        :color="
                            state.action == 'delete'
                                ? 'red darken-3'
                                : 'primary'
                        "
                        text
                        @click="executeAction(state.action, state.actionTarget)"
                    >
                        {{ state.action }}
                    </v-btn>
                </v-card-actions>
            </v-card>
        </v-dialog>
        <v-dialog v-model="showFolderPickerDialog" max-width="720">
            <v-card>
                <v-card-title>Select Folder</v-card-title>
                <v-card-text>
                    <div class="move-tree">
                        <MoveFolderTreeNode
                            v-for="node in editorFolderTree"
                            :key="node.id || node.path"
                            :node="node"
                            :selected-id="String(form.folderId || '')"
                            @select="selectEditorFolder"
                        />
                    </div>

                    <div class="move-selected mt-4">
                        <span class="text-medium-emphasis"
                            >Selected folder:</span
                        >
                        <span class="ml-2">
                            {{ editorFolderPath || "—" }}
                        </span>
                    </div>
                </v-card-text>
                <v-card-actions>
                    <v-spacer />
                    <v-btn
                        color="font-light"
                        @click="showFolderPickerDialog = false"
                    >
                        Close
                    </v-btn>
                </v-card-actions>
            </v-card>
        </v-dialog>
        <v-dialog
            v-model="state.showCloseDialog"
            max-width="520px"
            :persistent="saving"
        >
            <v-card>
                <v-card-title>Close editor</v-card-title>
                <v-card-text>
                    You have unsaved changes. What would you like to do?
                </v-card-text>
                <v-card-actions>
                    <v-spacer></v-spacer>

                    <v-btn
                        color="font-light"
                        text
                        :disabled="saving"
                        @click="state.showCloseDialog = false"
                    >
                        Cancel
                    </v-btn>

                    <v-btn
                        color="danger"
                        text
                        :disabled="saving"
                        @click="discardAndClose"
                    >
                        Discard & Close
                    </v-btn>

                    <v-btn
                        color="primary-light"
                        text
                        :loading="saving"
                        :disabled="
                            saving ||
                            !canEditCurrent ||
                            Object.values(validity)
                                .map((x) => !!x)
                                .includes(false)
                        "
                        @click="saveAndClose"
                    >
                        Save & Close
                    </v-btn>
                </v-card-actions>
            </v-card>
        </v-dialog>
    </div>
</template>

<script setup>
import { ref, computed, watch, reactive, nextTick } from "vue";
import { v4 as uuidv4 } from "uuid";
import { deepClone } from "~/utils/misc";
import {
    canEditConfiguration,
    canManageConfiguration
} from "~/utils/configurationPermissions";

import ConfigurationSidebar from "~/components/configuration/ConfigurationSidebar.vue";
import ConfigurationEditor from "~/components/configuration/ConfigurationEditor.vue";
import FolderBrowser from "~/components/configuration/FolderBrowser.vue";
import MoveFolderTreeNode from "~/components/configuration/browser/MoveFolderTreeNode.vue";

import { useConfigurationEditor } from "~/composables/useConfigurationEditor";
import { useConfigurationFolder } from "~/composables/useConfigurationFolder";

const { vNotEmpty, vNumber, vInteger } = useFormValidation();
const { $authStore, $api, $snackbar, $store } = useNuxtApp();

useSeoMeta({
    title: "Configurations",
    description: "Configuration management for xbat"
});

const validity = reactive({ settings: true, jobscript: true });

const settingsExpandedCookie = useCookie(
    "xbat_configuration-settings-expanded",
    { default: () => true }
);

const defaultForm = {
    jobscript: [
        {
            variantName: "Default Variant",
            "job-name": "",
            partition: "",
            nodes: 1,
            ntasks: 1,
            time: "01:00:00",
            output: ".xbat/outputs/%j.out",
            error: ".xbat/outputs/%j.out",
            script: "\n# Your script here\n"
        }
    ],
    variables: [],
    iterations: 1,
    enableLikwid: true,
    enableMonitoring: true,
    interval: 5,
    configurationName: "new configuration",
    folderId: "",
    sharedProjects: []
};

const folderSelect = ref([]);
const selectedFolderId = ref(null);
const configurationCache = ref({});
const form = ref(deepClone(defaultForm));
const editorRef = ref(null);
const formBeforeEdit = ref({});
const saving = ref(false);

const state = reactive({
    variantTab: 0,
    currentEdit: "",
    selectedEdit: [],
    action: null,
    actionTarget: null,
    showActionDialog: false,
    actionTargetName: null,
    showCloseDialog: false
});

const refreshAll = async () => {
    await fetchConfigurations();
    await refreshFolders();
    folderSelect.value = [];
};

const { data: partitions } = await useAsyncData(
    "slurm-partitions",
    () => $api.slurm.getPartitions(),
    { lazy: true }
);

const { data: configurations, refresh } = await useAsyncData(
    `configuration-page-configurations-${$authStore.user.user_name}`,
    async () => (await $api.configurations.get())?.data || []
);

const { data: folderTree, refresh: refreshFolders } = await useAsyncData(
    `configuration-page-folders-tree-${$authStore.user.user_name}`,
    async () => (await $api.configurationFolders.get())?.data || []
);

const setConfigurationCache = () => {
    const documents = deepClone(configurations.value || []);
    for (const doc of documents) {
        doc.configuration.sharedProjects ??= [];
    }

    configurationCache.value = Object.fromEntries(
        documents.map((doc) => [doc._id, doc])
    );

    formBeforeEdit.value = Object.fromEntries(
        documents.map((doc) => [doc._id, deepClone(doc.configuration)])
    );
};

setConfigurationCache();

const partitionTree = computed(() => {
    const items = [];
    for (let [key, value] of Object.entries(partitions.value || {})) {
        items.push({
            title: key,
            children: value.map((x) => ({ title: x }))
        });
    }
    return items;
});

const variableCount = computed(() => {
    return (
        form.value.variables?.filter((x) => x.key.length && x.values.length)
            .length || 0
    );
});

const fetchConfigurations = async () => {
    await refresh();
    // TODO known issue - this causes unsaved changes to be overwritten
    setConfigurationCache();
};

const currentEditNotYetSaved = computed(() =>
    (state.currentEdit || "").includes("-")
);

const currentConfiguration = computed(() =>
    state.currentEdit
        ? configurationCache.value[state.currentEdit] || null
        : null
);

const permissionContext = computed(() => ({
    userName: $authStore.user?.user_name || "",
    userLevel: $authStore.userLevel,
    UserLevelEnum: $authStore.UserLevelEnum,
    userProjects: $authStore.user?.projects || []
}));

const isDemoUser = computed(() => $authStore.user?.user_type === "demo");

const canManageCurrent = computed(() => {
    if (!state.currentEdit) return false;

    // Newly created configurations belong to the current user.
    if (currentEditNotYetSaved.value) return true;

    return canManageConfiguration(
        currentConfiguration.value,
        permissionContext.value
    );
});

const canEditCurrent = computed(() => {
    if (!state.currentEdit) return false;

    if (currentEditNotYetSaved.value) return true;

    return canEditConfiguration(
        currentConfiguration.value,
        permissionContext.value
    );
});

watch(
    () => state.selectedEdit,
    (v) => {
        if (!v || !v.length) {
            state.currentEdit = null;
            return;
        }

        const id = v[0];
        const configuration = configurationCache.value[id]?.configuration;

        if (!configuration) {
            state.currentEdit = null;
            return;
        }

        state.currentEdit = id;
        form.value = configuration;
        form.value.sharedProjects ??= [];

        if (!(id in formBeforeEdit.value)) {
            formBeforeEdit.value[id] = deepClone(form.value);
        }

        nextTick(() => {
            editorRef.value?.validateForms?.();
        });
    }
);

const normalizeVariables = (variables) => {
    if (!Array.isArray(variables)) return [];

    return variables.filter((variable) => variable?.key?.length);
};

const normalizeName = (v) => String(v || "").trim();

const sibConfigName = ({ name, folderId, excludeId = "" }) => {
    const targetName = normalizeName(name);
    const targetFolderId = String(folderId || "");

    return Object.entries(configurationCache.value || {}).some(([id, doc]) => {
        if (String(id) === String(excludeId)) return false;

        const cfg = doc?.configuration || {};
        return (
            String(cfg.folderId || "") === targetFolderId &&
            normalizeName(cfg.configurationName) === targetName
        );
    });
};

const getNextNewConfig = (folderId) => {
    const base = "new configuration";

    if (!sibConfigName({ name: base, folderId })) {
        return base;
    }

    let index = 2;
    let candidate = `${base} (${index})`;

    while (
        sibConfigName({
            name: candidate,
            folderId
        })
    ) {
        index += 1;
        candidate = `${base} (${index})`;
    }

    return candidate;
};

const getNextCopyConfig = (baseName, folderId) => {
    const base = normalizeName(baseName) || "new configuration";

    let candidate = `${base} (copy)`;
    let index = 2;

    while (
        sibConfigName({
            name: candidate,
            folderId
        })
    ) {
        candidate = `${base} (copy ${index})`;
        index += 1;
    }

    return candidate;
};

const addConfig = ({ presetId = "", folderId = "" } = {}) => {
    // generate random uuid as a temporary _id -> will be replaced after insertion to database
    const _id = uuidv4();
    const sourceDoc = presetId ? configurationCache.value[presetId] : null;

    if (presetId && !sourceDoc?.configuration) {
        $snackbar.show("Configuration not found");
        return;
    }

    const newConfig = deepClone(sourceDoc?.configuration || defaultForm);

    // Explicit destination takes precedence.
    // Otherwise, every new configuration or duplicate is created
    // inside the current user's Home folder.
    const targetFolderId = String(folderId || myHomeNode.value?.id || "");

    const nextName = sourceDoc
        ? getNextCopyConfig(
              sourceDoc.configuration.configurationName,
              targetFolderId
          )
        : getNextNewConfig(targetFolderId);

    configurationCache.value[_id] = {
        configuration: {
            ...newConfig,
            folderId: targetFolderId,
            configurationName: nextName,

            // Duplicates are private by default.
            // Sharing must be explicitly configured afterwards.
            sharedProjects: []
        },
        misc: {
            owner: $authStore.user.user_name
        }
    };

    state.selectedEdit = [_id];
};

const addVariant = () => {
    const copy = deepClone(form.value.jobscript[state.variantTab]);
    copy.variantName = `${copy.variantName} (copy)`;
    form.value.jobscript.push(copy);
    state.variantTab = form.value.jobscript.length - 1;
};

const resetForm = () => {
    if (
        !(state.currentEdit in formBeforeEdit.value) ||
        !Object.keys(formBeforeEdit.value[state.currentEdit]).length
    )
        return;
    configurationCache.value[state.currentEdit].configuration = deepClone(
        formBeforeEdit.value[state.currentEdit]
    );
    form.value = configurationCache.value[state.currentEdit].configuration;
};

const save = async () => {
    if (saving.value) return false;

    if ($store.demo) {
        $snackbar.show($store.demoMessage);
        return false;
    }

    if (isDemoUser.value) {
        $snackbar.show(
            "Demo users have read-only access. Changes will not be saved."
        );
        return false;
    }

    if (!canEditCurrent.value) {
        $snackbar.show("You do not have permission to edit this configuration");
        return false;
    }

    if (!validity.settings || !validity.jobscript) {
        return false;
    }

    const configId = state.currentEdit;
    const isNew = currentEditNotYetSaved.value;

    const targetFolderId = String(
        form.value.folderId || myHomeNode.value?.id || ""
    );

    const targetName = normalizeName(form.value.configurationName);

    if (!targetName) {
        $snackbar.show("Configuration name is required");
        return false;
    }

    if (
        sibConfigName({
            name: targetName,
            folderId: targetFolderId,
            excludeId: configId
        })
    ) {
        $snackbar.show(
            "A configuration with the same name already exists in this folder"
        );
        return false;
    }

    const existing = (configurations.value || []).find(
        (doc) => doc._id === configId
    );

    if (!isNew && !existing) {
        $snackbar.show("Configuration not found");
        return false;
    }

    const payload = deepClone(form.value);

    payload.folderId = targetFolderId;
    payload.configurationName = targetName;
    payload.variables = normalizeVariables(payload.variables);

    saving.value = true;

    try {
        const response = isNew
            ? await $api.configurations.post({
                  configuration: payload
              })
            : await $api.configurations.put(configId, {
                  ...existing,
                  configuration: payload
              });

        const savedId = String(response._id);
        const saved = deepClone(response);

        saved.configuration.sharedProjects ??= [];

        if (isNew) {
            delete configurationCache.value[configId];
            delete formBeforeEdit.value[configId];
        }

        configurations.value = [
            ...(configurations.value || []).filter(
                (doc) => doc._id !== savedId
            ),
            saved
        ];

        configurationCache.value[savedId] = deepClone(saved);

        formBeforeEdit.value[savedId] = deepClone(saved.configuration);

        if (state.currentEdit === configId) {
            state.currentEdit = savedId;
            form.value = configurationCache.value[savedId].configuration;

            if (isNew) {
                state.selectedEdit = [savedId];
            }
        }

        $snackbar.show(isNew ? "Created Configuration" : "Configuration Saved");

        return true;
    } catch (error) {
        $snackbar.show("Failed to save configuration");
        return false;
    } finally {
        saving.value = false;
    }
};

const {
    showFolderPickerDialog,
    editorFolderTree,
    editorFolderPath,
    discardAndClose,
    saveAndClose,
    requestCloseEditor,
    openFolderPicker,
    selectEditorFolder
} = useConfigurationEditor({
    state,
    form,
    defaultForm,
    configurationCache,
    formBeforeEdit,
    currentEditNotYetSaved,
    folderTree,
    userName: $authStore.user.user_name,
    save,
    resetForm
});

const persistedConfigurationCache = computed(() =>
    Object.fromEntries(
        (configurations.value || []).map((doc) => [doc._id, doc])
    )
);

const { selectedFolderNode, selectedFolderConfigs, myHomeNode, isManager } =
    useConfigurationFolder({
        folderTree,
        configurationCache: persistedConfigurationCache,
        selectedFolderId,
        userName: $authStore.user.user_name,
        userProjects: $authStore.user?.projects || [],
        userLevel: $authStore.userLevel,
        managerLevel: $authStore.UserLevelEnum.manager
    });

const setAction = (action, target) => {
    state.action = action;
    state.actionTarget = target;
    state.showActionDialog = true;
    state.actionTargetName =
        target in configurationCache.value
            ? configurationCache.value[target].configuration.configurationName
            : target;
    state.selectedEdit = [target];
};

const executeAction = async (action, target) => {
    if ($store.demo) {
        $snackbar.show($store.demoMessage);
        state.showActionDialog = false;
        return;
    }

    if (action === "delete") {
        const targetDoc = configurationCache.value[target];

        if (!canManageConfiguration(targetDoc, permissionContext.value)) {
            $snackbar.show(
                "You do not have permission to delete this configuration"
            );

            state.showActionDialog = false;
            return;
        }

        const isPersisted = (configurations.value || []).some(
            (doc) => String(doc._id) === String(target)
        );

        delete configurationCache.value[target];

        if (isPersisted) {
            await $api.configurations.delete(target);
            await fetchConfigurations();
        }

        if (String(target) === String(state.currentEdit)) {
            state.selectedEdit = [];
        }

        state.showActionDialog = false;
        $snackbar.show("Deleted configuration");
        return;
    }

    state.showActionDialog = false;
};

const removeVariant = (i) => {
    if (form.value.jobscript.length < 2) return;
    state.variantTab = form.value.jobscript.length - 2;

    form.value.jobscript.splice(i, 1);
};

// TODO workaround due to internal vuetify bug that resets variantTab to undefined when splicing v-model of tabs
watch(
    () => state.variantTab,
    (v) => {
        if (v === undefined) {
            nextTick(() => {
                state.variantTab = form.value.jobscript.length - 1;
            });
        }
    }
);

watchEffect(() => {
    if (state.currentEdit) return;

    if (selectedFolderId.value) return;

    if (myHomeNode.value?.id) {
        selectedFolderId.value = String(myHomeNode.value.id);
    }
});
</script>

<style lang="scss" scoped>
@use "~/assets/css/colors.scss" as *;
.empty {
    display: flex;
    align-items: center;
    justify-content: center;
    text-align: center;

    height: 100%;
    width: 100%;

    font-size: 1rem;
    color: $font-light;
    font-style: italic;
}
</style>
