#!/bin/bash

fail() {
	printf 'Error: %s\n' "$*" >&2
	exit 1
}

show_help() {
	cat <<'HELP'
Usage: generate-xbatd-conf [--output <path>] [--force]
       generate-xbatd-conf --stdout
       generate-xbatd-conf --help

  --output <path>  Output file (default: /etc/xbatd/xbatd.conf)
  --stdout         Print configuration to stdout
  --force          Replace an existing output file without confirmation
  --help, -h       Show this help message
HELP
}

# Read INI values as data, without evaluating shell expressions.
generate_config() {
	awk '
        function trim(value) {
            sub(/^[[:space:]]+/, "", value)
            sub(/[[:space:]]+$/, "", value)
            return value
        }

        function fail(message) {
            print "Error: " message > "/dev/stderr"
            failed = 1
            exit 1
        }

        BEGIN {
            count = split("restapi.host restapi.port restapi.client_id restapi.client_secret clickhouse.external_host clickhouse.daemon_port clickhouse.database clickhouse.daemon_user clickhouse.daemon_password clickhouse.ssl", keys, " ")

            for (i = 1; i <= count; i++)
                required[keys[i]] = 1
        }

        {
            line = trim($0)

            if (line == "" || line ~ /^[#;]/)
                next

            if (line ~ /^\[[^][]+\]$/) {
                section = tolower(trim(substr(line, 2, length(line) - 2)))
                next
            }

            if (line ~ /^\[/)
                fail("Invalid section header at line " NR)

            if (section != "restapi" && section != "clickhouse")
                next

            pos = index(line, "=")

            if (!pos)
                fail("Invalid entry in [" section "] at line " NR)

            key = section "." tolower(trim(substr(line, 1, pos - 1)))

            if (!(key in required))
                next

            if (key in values)
                fail("Duplicate configuration key: " key)

            values[key] = trim(substr(line, pos + 1))
        }

        END {
            if (failed)
                exit 1

            for (i = 1; i <= count; i++) {
                key = keys[i]

                if (!(key in values) || values[key] == "")
                    fail("Missing or empty configuration key: " key)

                if (key == "restapi.port" || key == "clickhouse.daemon_port") {
                    if (values[key] !~ /^[0-9]+$/ ||
                        values[key] + 0 < 1 ||
                        values[key] + 0 > 65535)
                        fail("Invalid port: " key)

                    values[key] = sprintf("%d", values[key] + 0)
                }
            }

            ssl = values["clickhouse.ssl"]

            if (ssl == "true" || ssl == "1")
                ssl = "true"
            else if (ssl == "false" || ssl == "0")
                ssl = "false"
            else
                fail("Invalid boolean: clickhouse.ssl")

            print "# Auto-generated configuration file for xbatd"
            print "[general]"
            print "# [debug|info|warning|error]"
            print "log_level = info"
            print "log_level_file = debug"

            print "\n[restapi]"
            print "host=" values["restapi.host"]
            print "port=" values["restapi.port"]
            print "client_id=" values["restapi.client_id"]
            print "client_secret=" values["restapi.client_secret"]

            print "\n[clickhouse]"
            print "host=" values["clickhouse.external_host"]
            print "port=" values["clickhouse.daemon_port"]
            print "database=" values["clickhouse.database"]
            print "user=" values["clickhouse.daemon_user"]
            print "password=" values["clickhouse.daemon_password"]
            print "ssl=" ssl
        }
    ' <"$1"
}

main() (
	set -euo pipefail
	umask 077

	local config_path="$1" default_output="$2"
	shift 2

	local output_path="$default_output"
	local use_stdout=false output_set=false force=false

	while (($# > 0)); do
		case "$1" in
		--output)
			[[ $# -ge 2 && -n "$2" && "$2" != -* ]] ||
				fail "--output requires a file path"

			output_path="$2"
			output_set=true
			shift 2
			;;
		--stdout)
			use_stdout=true
			shift
			;;
		--force)
			force=true
			shift
			;;
		--help | -h)
			show_help
			exit 0
			;;
		*)
			fail "Unknown argument: $1"
			;;
		esac
	done

	if [[ "$use_stdout" == true &&
		("$output_set" == true || "$force" == true) ]]; then
		fail "--stdout cannot be combined with --output or --force"
	fi

	[[ -f "$config_path" && -r "$config_path" ]] ||
		fail "Cannot read source configuration: $config_path"

	local config_contents
	config_contents="$(generate_config "$config_path")" ||
		fail "Could not generate configuration"

	if [[ "$use_stdout" == true ]]; then
		printf '%s\n' "$config_contents"
		exit 0
	fi

	((EUID == 0)) ||
		fail "Root privileges are required to write the configuration"

	[[ "$output_path" != */ ]] ||
		fail "Output must be a file path: $output_path"

	local output_dir
	output_dir="$(dirname -- "$output_path")"

	if [[ "$output_path" == "$default_output" ]]; then
		mkdir -p -m 0700 -- "$output_dir"
	fi

	[[ -d "$output_dir" ]] ||
		fail "Output directory does not exist: $output_dir"

	output_dir="$(realpath -e -- "$output_dir")"
	output_path="$output_dir/$(basename -- "$output_path")"

	# Only write credentials in a trusted directory hierarchy.
	local dir="$output_dir" owner mode metadata

	while :; do
		metadata="$(stat -c '%u %a' -- "$dir")"
		IFS=' ' read -r owner mode <<<"$metadata"

		[[ "$owner" == 0 ]] ||
			fail "Directory must be owned by root: $dir"

		if (((8#$mode & 0022) != 0)); then
			[[ "$dir" != "$output_dir" ]] &&
				(((8#$mode & 01000) != 0)) ||
				fail "Unsafe writable directory: $dir"
		fi

		[[ "$dir" == / ]] && break
		dir="$(dirname -- "$dir")"
	done

	[[ ! "$output_path" -ef "$config_path" ]] ||
		fail "Output must not overwrite the source configuration"

	[[ ! -L "$output_path" ]] ||
		fail "Output must not be a symbolic link: $output_path"

	local answer replace="$force"

	if [[ -e "$output_path" ]]; then
		[[ -f "$output_path" ]] ||
			fail "Output must be a regular file: $output_path"

		if [[ "$force" == false ]]; then
			[[ -t 0 ]] ||
				fail "Output already exists: $output_path. Use --force to overwrite it."

			while true; do
				printf 'Configuration already exists at %s. Overwrite? [Y/n] ' \
					"$output_path" >&2

				if ! IFS= read -r answer; then
					fail "Generation cancelled; existing configuration unchanged"
				fi

				case "${answer,,}" in
				'' | y | yes)
					replace=true
					break
					;;
				n | no)
					fail "Generation cancelled; existing configuration unchanged"
					;;
				*)
					printf 'Please answer yes or no.\n' >&2
					;;
				esac
			done
		fi
	fi

	local tmp_path
	tmp_path="$(mktemp -- "$output_dir/.xbatd.conf.XXXXXX")"

	trap 'rm -f -- "$tmp_path"' EXIT
	trap 'exit 130' INT
	trap 'exit 143' TERM

	printf '%s\n' "$config_contents" >"$tmp_path"

	chown root:root -- "$tmp_path"
	chmod 0600 -- "$tmp_path"

	if [[ "$replace" == true ]]; then
		mv -fT -- "$tmp_path" "$output_path"
	else
		ln -T -- "$tmp_path" "$output_path" ||
			fail "Could not create output file: $output_path"
	fi

	printf 'Configuration written to %s\n' "$output_path"
)

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
	main /etc/xbat/xbat.conf /etc/xbatd/xbatd.conf "$@"
fi
