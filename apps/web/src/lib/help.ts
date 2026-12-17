/**
 * The in-app how-to guides.
 *
 * Organised the Diátaxis way (https://diataxis.fr), which most documentation sites
 * follow: each section first *explains* what it is for, then gives *how-to guides*
 * — one goal each, titled "How to …", with what you need and numbered steps. A
 * guide never mixes two goals, so a member looking for one task finds exactly it.
 *
 * Text is written against the screens as they are: button and field names appear
 * in **bold** exactly as on the page. A change to a page's labels is a change here.
 */

import { BENCHMARK_FIELDS, METRIC_TERMS } from "@/lib/evaluationTerms";
import type { NavIcon } from "@/lib/navigation";
import { describeStatus, statusGroup, type StatusKind } from "@/lib/statuses";
import type { InstallationRole } from "@/types";

export interface HowTo {
  /** "How to …", one goal. */
  title: string;
  /** Who can do it, or what must already be true. */
  needs?: string;
  steps: string[];
  /** A caution or tip shown after the steps. */
  note?: string;
}

export interface HelpSection {
  id: string;
  title: string;
  /** What the section is for: one or two paragraphs. */
  about: string[];
  howTos: HowTo[];
  /**
   * Status groups shown in this section, each rendered as a table of what every
   * value means. Read from the same glossary as the info button beside a chip.
   */
  statuses?: StatusKind[];
  /** Terms the section's page uses, each with what it means: a field, a metric. */
  terms?: { term: string; meaning: string }[];
}

export interface HelpTopic {
  id: string;
  title: string;
  /** The page this topic documents; absent for the getting-started topic. */
  href?: string;
  icon: NavIcon | "help";
  /** Capabilities that open the page; empty means every signed-in member. */
  anyOf: readonly string[];
  /** The kind of deployment the page exists on, when only one: a mirror's settings. */
  installation?: InstallationRole;
  /** Who it is for, in words. */
  audience: string;
  summary: string;
  sections: HelpSection[];
}

const STEWARD = "Data stewards and admins.";
//: Handing out access is administrative: a steward can read the rules, not write them.
const ADMIN = "Admins.";

export const HELP_TOPICS: readonly HelpTopic[] = [
  {
    id: "getting-started",
    title: "Getting started",
    icon: "help",
    anyOf: [],
    audience: "Everyone.",
    summary: "Signing in, joining from an invitation, finding your way, and what each role can do.",
    sections: [
      {
        id: "signing-in",
        title: "Signing in",
        about: [
          "The Lab AI Assistant is for lab members only: there is no public access and no self-registration. Every account comes from an administrator's invitation, and every page except sign-in and the invitation page needs you to be signed in.",
          "If you open a page while signed out, you are sent to sign in and brought back to that page afterwards. A session lasts a working day; signing out ends it on every device at once.",
        ],
        howTos: [
          {
            title: "How to sign in",
            needs: "An account, created by accepting an invitation.",
            steps: [
              "Open the app's address. If you are not signed in, the **Sign in** page opens.",
              "Enter your **Email** and **Password**.",
              "Select **Sign in**. You land on the page you were going to, or on **Ask**.",
            ],
            note: "If sign-in says your access is suspended, your password was right but an admin has suspended your membership. Ask an admin to reinstate it.",
          },
          {
            title: "How to sign out",
            steps: ["Select **Sign out** at the bottom of the sidebar."],
            note: "Signing out ends every session you have, not only the one in this browser.",
          },
        ],
      },
      {
        id: "invitations",
        title: "Accepting an invitation",
        about: [
          "An admin invites you by sending a link, or a temporary password. Either one is for your address only, works once, and expires (after seven days unless the admin chose otherwise). If the admin invites you again, the earlier one stops working.",
          "With a link, if you already have an account with the same email, you join with your existing password; otherwise you choose one. With a temporary password, you sign in with it once and then choose your own.",
        ],
        howTos: [
          {
            title: "How to join with a new account",
            needs: "An invitation link sent to your address.",
            steps: [
              "Open the link. The page says which workspace and role you are invited to.",
              "Optionally enter your **Full name**.",
              "Enter a **Password** of at least 12 characters, and repeat it.",
              "Select **Create account and join**. You arrive signed in.",
            ],
          },
          {
            title: "How to join with an account you already have",
            steps: [
              "Open the link.",
              "Enter **Your existing password**.",
              "Select **Join**.",
            ],
            note: "If the page says the invitation is not valid, it has expired, been used, or been replaced. Ask an admin for a new link.",
          },
          {
            title: "How to join with a temporary password",
            needs: "A temporary password sent to your address.",
            steps: [
              "Open the sign-in page and enter your **Email** and the temporary password. Capitals, spaces and dashes do not matter.",
              "Optionally enter your **Full name**.",
              "Enter a **New password** of at least 12 characters, and repeat it.",
              "Select **Set password and sign in**. From then on, sign in with your new password.",
            ],
            note: "If sign-in says the temporary password has expired or was replaced, ask an admin for a new one.",
          },
        ],
      },
      {
        id: "sidebar",
        title: "Finding your way: the sidebar",
        about: [
          "The sidebar on the left lists the pages your role can use, grouped into Research, Curation, Publishing, Administration and Help. After you sign in, only the group holding the current page is open; the groups you open stay open in this browser.",
          "You can hide the sidebar down to a strip of icons to make room for wide tables. Hover over an icon, or move to it with the keyboard, to see its name.",
        ],
        howTos: [
          {
            title: "How to open or close a group",
            steps: ["Select the group's name (for example **Curation**). Select it again to close it."],
          },
          {
            title: "How to hide or show the sidebar",
            steps: [
              "Select the square button at the top of the sidebar (**Hide navigation**).",
              "To bring it back, select the same button (**Show navigation**).",
            ],
          },
        ],
      },
      {
        id: "live-updates",
        title: "Lists that update themselves",
        about: [
          "Work such as searching the sources, fetching full texts, indexing a release, extraction and evaluation runs happens in the background. Each list that shows such work has an indicator in its header.",
          "**Updating live**, with a pulsing dot, means something in the list is still in progress, or you have just changed something: the list is read again every few seconds until the work settles. Otherwise the header says when the list was last updated. Reading pauses while the browser tab is hidden and resumes when you return.",
        ],
        howTos: [
          {
            title: "How to update a list now",
            steps: ["Select **Refresh** next to the indicator in the list's header."],
          },
        ],
      },
      {
        id: "tables",
        title: "Sorting and searching tables",
        about: [
          "Every table can be sorted by any of its columns. A table of events or anything dated starts newest first; others start in a useful order, such as the most-used first.",
          "A table with more than ten rows shows a search box above it. Only the rows containing every word you type stay, and the count beside the box says how many match. A long list is shown a page at a time, with **Previous** and **Next** and a count such as “51–100 of 3,420”, which some lists also show at the top beside a **Rows** menu (10 to 200 a page). There, sorting by a header orders the page on screen, and a search box with a **Search** button looks through every row, not only the page. Times are shown and searched in UTC, as `2026-11-23 16:17`: type a day, or a day and a time. A long panel can be folded to its title with the arrow beside it, and stays folded on this browser.",
        ],
        howTos: [
          {
            title: "How to sort a table",
            steps: [
              "Select a column's header. The arrow beside it shows the order.",
              "Select the same header again to reverse the order.",
            ],
            note: "Empty values stay at the bottom whichever way you sort.",
          },
          {
            title: "How to search a long table",
            steps: [
              "Type in the search box above the table. Words can come in any order.",
              "Clear the box to see every row again.",
            ],
          },
        ],
      },
      {
        id: "deleting",
        title: "What can be deleted, and when",
        about: [
          "Something can be deleted only while nothing else depends on it. Where deletion is allowed a red **Delete** button appears; where it is missing, the item is part of the record others rely on and stays. Every deletion asks first, is recorded in the audit log, and cannot be undone.",
          "Members, candidates, papers, files, values and reviews are not deleted one by one: exclude, withdraw or reject them instead, so the history of what was decided stays complete. The one exception is deleting a whole scope, which takes the papers only it found with it.",
        ],
        howTos: [
          {
            title: "How to delete something",
            steps: [
              "Find it in its list and select **Delete**. If there is no Delete button, it cannot be deleted.",
              "Read the question: it says what else goes with it. Select OK to delete, or Cancel to keep it.",
            ],
            note: "If the server finds a reason the page could not see, such as a later run of the same search, the deletion is refused and the message says what to do first.",
          },
          {
            title: "How to delete a discovery run",
            needs: "A degraded, failed or cancelled run, or a frozen run that found nothing.",
            steps: [
              "On **Collections**, select **Delete** on the discovery run.",
              "The pages it fetched go with it, and the next run of the same search starts again from where this one started.",
            ],
            note: "It waits while work for it is still queued, and while a later run of the same search may be reusing its pages: delete the later run first. A frozen run with candidates stays, because decisions, acquisitions and releases point at them.",
          },
          {
            title: "How to delete an extraction run or a draft template",
            needs: "A finished run in which every batch failed or was cancelled; a draft template version no run used and no value was extracted with.",
            steps: [
              "On **Datasheets**, select **Delete** on the run or the template version.",
              "The run's papers are queued again by the next run.",
            ],
            note: "A run with a succeeded batch stays: that batch marks its papers as done. Approved and retired templates record what produced reviewed values.",
          },
          {
            title: "How to delete a draft release",
            needs: "A draft or rejected release, never approved, that no other release builds on, no evaluation ran against and no conversation is pinned to.",
            steps: ["On **Releases**, select **Delete** on the release."],
            note: "From approval on, a release is indexed and may have been served, so it stays.",
          },
          {
            title: "How to delete an evaluation run or a benchmark",
            needs: "A failed or cancelled run whose answers were not assigned for review; a benchmark version no run measured against.",
            steps: ["On **Evaluation**, select **Delete** on the run or the benchmark version."],
            note: "A succeeded run is a record for comparisons, even when its gates failed.",
          },
          {
            title: "How to delete an invitation",
            needs: "A revoked or expired invitation.",
            steps: [
              "On **Members**, select **Revoke** first if the invitation is still open.",
              "Select **Delete** on the revoked or expired invitation.",
            ],
            note: "An accepted invitation records how a member joined, so it stays.",
          },
        ],
      },
      {
        id: "statuses",
        title: "What a status means",
        statuses: ["flag"],
        about: [
          "Statuses appear as small coloured labels, such as **running**, **degraded_partial** or **awaiting_user**. The label is the status's exact name, so it matches what the server records. Colour gives the gist: green is done, amber needs attention or is in progress, red has failed.",
          "Beside each status is an **ⓘ** button. Select it to see a short description of what that status means there; the same word can mean different things in different places. Each page's guide also has a table of every status it can show, under **Statuses**.",
        ],
        howTos: [
          {
            title: "How to find out what a status means",
            steps: [
              "Select the **ⓘ** button beside the status.",
              "Read the description. Select the button again, press Escape or click elsewhere to close it.",
            ],
            note: "To see every status a page can show, open its guide and scroll to **Statuses**.",
          },
        ],
      },
      {
        id: "roles",
        title: "Roles and what they can do",
        about: [
          "Your role decides which pages you see and what you can change there. **Researchers** ask questions and read analytics. **Reviewers** also review extracted claims, grade evaluation answers and decide identity conflicts. **Data stewards** also build collections, run extraction, make releases and run evaluations. **Admins** can do everything, including managing members and reading operations.",
          "Hiding a page is a courtesy: the server checks every action against your role, so a button you can see but may not use is refused with an explanation.",
        ],
        howTos: [
          {
            title: "How to see your role",
            steps: ["Look at the bottom of the sidebar: your email and role are shown above **Sign out**."],
          },
        ],
      },
    ],
  },
  {
    id: "ask",
    title: "Ask",
    href: "/ask",
    icon: "ask",
    anyOf: ["ask"],
    audience: "Everyone with the researcher role or above.",
    summary: "Ask the published corpus a question and check every citation against its source.",
    sections: [
      {
        id: "asking",
        title: "Asking a question",
        about: [
          "Ask answers questions from the published corpus only: the release currently being served. It first retrieves the passages most relevant to your question, shows them as **Sources** on the right, and then writes an answer that cites them. Each source names its paper (authors, journal, year, and DOI or PubMed links), where in the paper the passage is, and the passage itself. **Collection** narrows it to the papers one collection found; it offers only the collections you may read, and *Everything you can read* — the default — is wider than picking every entry, because a paper no collection found belongs under none of them and is still read.",
          "Every citation in the answer is a small number, the number of its source. A citation the system cannot verify is shown as flagged (a **?** for a source it never supplied) rather than hidden, so you always know which claims are backed.",
        ],
        howTos: [
          {
            title: "How to ask a question",
            steps: [
              "Type your question in the box at the bottom of the conversation. Shift+Enter starts a new line.",
              "Press Enter or select **Ask**. The sources appear on the right as soon as retrieval finishes; the answer follows word by word. **Stop** ends an answer early, and it is not saved.",
              "To ask a follow-up, type it in the same box. The conversation keeps its context.",
            ],
            note: "Ask about what the papers report, as specifically as you can: strain, product, condition. The answer will say when the corpus does not cover something.",
          },
          {
            title: "How to check a citation",
            steps: [
              "Select a citation number in the answer. Its source is marked under **Sources** and opens in context.",
              "Read the whole paragraph, with the cited passage marked, and where it is in the paper: its section, which paragraph, and for a PDF the page.",
            ],
            note: "To see an earlier answer's sources, select **sources** under that answer. Once an answer is finished, **Cited** above the sources shows only those it cited, and **All** brings the rest back; your choice is remembered on this browser.",
          },
          {
            title: "How to copy or save an answer",
            steps: [
              "Under the finished answer, select **Copy** to copy it, or **Download** to save it as a Markdown file.",
              "Paste or open it where you need it. Its citations are numbered in the order the answer uses them, with a reference list (authors, title, journal, year, DOI, PMID) underneath.",
            ],
            note: "The numbers in the copy can differ from those on the page: on the page a number is the source's place in the sources list.",
          },
        ],
      },
      {
        id: "sessions",
        title: "Conversations",
        about: [
          "Each conversation is a session, named after its first question. **Sessions**, above the conversation, opens the list over the page and closes again when you choose one, so the answer has the room. Sessions are private to you, except that admins of the workspace can read them (see below).",
        ],
        howTos: [
          {
            title: "How to start a new conversation",
            steps: ["Select **New session**, above the conversation, then ask your question."],
          },
          {
            title: "How to rename or delete a conversation",
            steps: [
              "Select **Sessions** to open the list.",
              "Select **rename** beside it and type the new title, or select **delete** and confirm.",
            ],
            note: "Deleting removes the conversation from your list for good; it does not give back the tokens it used.",
          },
        ],
      },
      {
        id: "feedback",
        title: "Telling us whether an answer helped",
        about: [
          "Under each finished answer you can mark it **useful** or **not useful**. Rating shares that question and answer with the people who evaluate the corpus, without your name, and is how weak areas are found: an answer marked not useful often becomes a benchmark question.",
        ],
        howTos: [
          {
            title: "How to give feedback on an answer",
            steps: ["Under the answer, select **useful** or **not useful**."],
          },
        ],
      },
      {
        id: "allowance",
        title: "Your token allowance and who can read your chats",
        about: [
          "Each answer uses tokens (the model's unit of text), and each member has an allowance in total. The line under the question box shows how much you have used. When it is used up, asking is paused until an admin raises your limit.",
          "If the line says admins can read your conversations, this workspace allows admins to open members' chats. Every such read is recorded in the audit log with the admin's name.",
        ],
        howTos: [
          {
            title: "How to see how much of your allowance is left",
            steps: ["Look under the question box on **Ask**: it shows tokens used out of your limit."],
            note: "To get more, ask an admin: they set limits on the **Members** page.",
          },
        ],
      },
    ],
  },
  {
    id: "search",
    title: "Search",
    href: "/search",
    icon: "search",
    anyOf: ["search"],
    audience: "Everyone with the researcher role or above.",
    summary: "Find passages in the published papers, with their papers and where they are, without a model writing an answer.",
    sections: [
      {
        id: "searching",
        statuses: ["found_by"],
        title: "Searching the corpus",
        about: [
          "Search runs the same retrieval as **Ask**, on the same release and with the same access, and stops before an answer is written: the passages are the result. Nothing is sent to a model, nothing is saved, and no token allowance is used. **Collection** narrows it to the papers one collection found; it offers only the collections you may read, and *Everything you can read* — the default — is wider than picking every entry, because a paper no collection found belongs under none of them and is still read.",
          "A passage is found by its **words** (it holds every word, or each quoted phrase exactly) or by its **meaning** (it is close to the query even in other words), and each result says which. Words of your query are marked in the passage.",
        ],
        howTos: [
          {
            title: "How to search for passages",
            steps: [
              "Type what you are looking for: words, a \"quoted phrase\", or for alternatives (oleic or linoleic), and -word to leave a word out.",
              "Narrow to one **Collection** if you want only what that collection found, or leave it on everything you can read.",
              "Choose **Find by**: words and meaning, words only, or meaning only. Choose how many **Passages** to show.",
              "Select **Search**. Each passage shows its paper (authors, journal, year, DOI and PubMed links), its section and page, and how it was found.",
            ],
            note: "Words only is the strictest: use it with a quoted phrase to find exactly that wording. Meaning only finds passages that say the same thing differently.",
          },
          {
            title: "How to read a passage in its paper",
            steps: [
              "Select **Open in its paper** under the passage.",
              "Read the whole paragraph, with the passage marked, and where it is: its section, which paragraph, and for a PDF the page.",
            ],
          },
        ],
      },
    ],
  },
  {
    id: "analytics",
    title: "Analytics",
    href: "/analytics",
    icon: "analytics",
    anyOf: ["view_analytics"],
    audience: "Everyone with the researcher role or above.",
    summary: "What the served release contains: counts, publication years, venues, subjects and sources.",
    sections: [
      {
        id: "counts",
        title: "Release counts",
        about: [
          "The tiles at the top describe the release being served: **Works** (papers), **Renditions** (parsed full texts), **Claims** (reviewed extracted values), and **Chunks** (searchable passages). Counts follow the same access rules as Ask, so they show what you can see.",
          "**Withheld by policy** is the amount of material you may not open. Stewards see the number; others see that some is withheld, which is what they need to ask for access.",
        ],
        howTos: [
          {
            title: "How to see what the current release contains",
            steps: ["Open **Analytics**. The release name and its counts are at the top."],
          },
        ],
      },
      {
        id: "landscape",
        title: "Years, venues, subjects and sources",
        about: [
          "**Publication years** shows how the corpus spreads over time, **Venues** the journals it draws on, **Subject terms** the subjects the sources assigned, and **Source contribution** how many papers each search source found, including those only it found.",
          "Use them to judge coverage: a gap in years or a missing journal is a reason to widen a collection's scope.",
        ],
        howTos: [
          {
            title: "How to check which sources a collection depends on",
            steps: [
              "Open **Analytics** and scroll to **Source contribution**.",
              "Compare each source's unique contribution: a source that adds nothing unique could be dropped from the scope; one that adds many is essential.",
            ],
          },
        ],
      },
    ],
  },
  {
    id: "collections",
    title: "Collections",
    href: "/collections",
    icon: "collections",
    anyOf: ["manage_scope", "run_discovery", "decide_identity", "decide_rights", "acquire"],
    audience: "Data stewards and admins; reviewers can decide identity conflicts.",
    summary: "Define what to collect, search the sources, decide what belongs, and get the full texts.",
    sections: [
      {
        id: "scopes",
        statuses: ["approval"],
        title: "Scopes",
        about: [
          "A scope says what a collection is for and where to search: a **Purpose** and **Intended uses** for the people who review and use it, **Screening rules** that decide candidates, and a query for each source (PubMed, Europe PMC, Crossref, OpenAlex, DataCite) in that source's own syntax. Purpose and intended uses are never read to decide a paper or to search a source: write what belongs and what does not in Purpose, for people. What is searched is each source's query; what is decided automatically is the screening rules.",
          "A scope starts as a draft. Its gate checks that it is complete enough to run; once approved, discovery can search with it. Until then a draft can be corrected, saved as a new version, or deleted. Approved scopes cannot be changed: they are a record of exactly what was searched. **Scopes** appears only to the people who build collections — data stewards, and anyone who runs discovery: a scope names what was looked for, which is a different thing from the papers it found, and reviewing duplicates or candidates on this page needs none of it.",
        ],
        howTos: [
          {
            title: "How to create a scope",
            needs: STEWARD,
            steps: [
              "On **Collections**, select **New scope**.",
              "Enter a **Name** and, under **Purpose**, what the collection is for, what belongs in it and what does not.",
              "Under **Screening rules**, list the **Concepts** a relevant paper mentions and any **Exclusion terms** (see Screening rules and review history, below).",
              "Under **Intended uses**, say what the collection is for, one per line (for example literature search).",
              "Under sources, tick each source to search and type its query (or write them with the organism lookup, below).",
              "Select **Save as draft**.",
            ],
            note: "The gate needs a purpose, intended uses and a query that compiles for every ticked source.",
          },
          {
            title: "How to fix a scope whose gate fails",
            needs: STEWARD,
            steps: [
              "Select **Edit** on the draft. The form opens with its values.",
              "Correct what the gate listed.",
              "Select **Save changes** to correct this version, or **Save as v2** (the next version number) to keep it unchanged and add a new draft.",
              "Select **Check gate** again, then **Approve**.",
            ],
            note: "Only unapproved versions can be edited. An approved scope is the record of what was searched: to change it, select **New version** on it.",
          },
          {
            title: "How to delete a draft scope version",
            needs: STEWARD,
            steps: ["Select **Delete** on the draft and confirm."],
            note: "This deletes that one unapproved version. To delete a scope with everything it found, see the next how-to.",
          },
          {
            title: "How to choose who may reach a scope",
            needs: ADMIN,
            steps: [
              "On **Collections**, select **Access** on any approved or retired version of it.",
              "The rules apply to the whole scope, every version of it, now and later.",
              "Choose a role and select **Add rule**. Everyone holding that role can then reach the scope's papers when they ask a question, and those papers go into releases and exports they make.",
              "**Remove** takes a rule away; anyone it was the only rule for stops reaching the scope.",
            ],
            note: "With no rule at all, only admins reach a scope: an admin reaches everything without one, which is what keeps a workspace recoverable. A scope that existed before access control was switched on carries a rule for each of researcher, reviewer and data_steward, marked as carried over, so nothing was taken away when it arrived. A new scope starts with none.",
          },
          {
            title: "How to delete a whole scope",
            needs: STEWARD,
            steps: [
              "On **Collections**, select **Delete scope** on any approved or retired version of it.",
              "Read what would go: every version, its discovery runs with the pages they fetched, and every paper only this scope found, with its decisions, duplicate pairs, full texts, extracted values and review history. Papers another scope also found stay, without this scope's records of them.",
              "Type the scope's name and select **Delete the scope**.",
            ],
            note: "It is refused while a release past draft holds its papers or names its versions, a question was answered or an evaluation ran on a release that holds them, work for it is still queued or running, or another scope searched a source with the same query. Draft releases holding its papers go with it. The audit log keeps a record of the deletion, which cannot be undone.",
          },
          {
            title: "How to approve a scope",
            needs: STEWARD,
            steps: [
              "Select **Check gate** on the scope. A passing gate says how many sources compiled; a failing one lists what is missing.",
              "When it passes, select **Approve**.",
            ],
          },
        ],
      },
      {
        id: "scope-rules",
        statuses: ["review_step"],
        title: "Screening rules and review history",
        about: [
          "A scope's **Concepts** and **Exclusion terms** decide candidates automatically. A paper's score is the share of concepts it mentions; a concept can list alternatives separated by | (yarrowia | y. lipolytica). An exclusion term excludes outright. A paper with no abstract is never excluded for missing a concept: its title alone is no evidence, so it is left for review. Three fields of each candidate are read, as the sources reported them: its **title** (one, from the most authoritative source that gave one: Crossref or DataCite, then Europe PMC or PubMed, then OpenAlex), its **abstract** (one, chosen the same way, from Crossref, Europe PMC, PubMed or OpenAlex) and its **subject terms** (the topic labels OpenAlex assigns, up to 20, and the MeSH headings PubMed indexes, up to 40). The journal, authors, year, author keywords and full text are not read. Papers found before these sources supplied abstracts get them when the scope's discovery is run again. Case is ignored, and a term matches anywhere in the text, even inside a longer word (plant also matches implant).",
          "An approved scope is frozen, so changing its rules means a new version. **Apply rules** then re-decides the candidates with that version, but never a candidate a person decided one by one. A candidate decided in bulk with a filter is left alone too, unless you tick **Also screen again the candidates included or excluded with a filter**: do that after the abstracts arrive, when a filter chose from titles alone. Every step under a scope (its approval, frozen runs, rules applied, filters, merges, single decisions) is kept in its **History**.",
        ],
        howTos: [
          {
            title: "How to see what a frozen scope contains",
            steps: [
              "On **Collections**, select **View** on the approved scope.",
              "Its purpose, intended uses, screening rules and source queries show read-only. Select **View** again to close it.",
            ],
          },
          {
            title: "How to change a frozen scope's rules and apply them",
            needs: STEWARD,
            steps: [
              "Select **New version** on the approved scope. The form opens with its values; the approved version stays as it is.",
              "Under **Screening rules**, add or change the **Concepts** and **Exclusion terms**, and the percentages if needed.",
              "Select **Save as v2** (the next version number), then **Check gate** and **Approve** on the new draft.",
              "Select **Apply rules** on the new version. The preview says how many candidates would change, why, and how many were decided by a person and are left alone.",
              "Select **Change N candidates** and confirm.",
            ],
            note: "The preview changes nothing. Each change is recorded with the version and the reason, and the whole application is one step in that version's history.",
          },
          {
            title: "How to see what was done under a scope",
            steps: [
              "Select **History** on an approved scope.",
              "Each step says what was done, by whom and when, newest first. Page through with **Next**.",
            ],
            note: "A decision made by hand is listed under the scope version approved most recently at the time.",
          },
        ],
      },
      {
        id: "query-lookup",
        title: "Writing queries from an organism and a product",
        about: [
          "The literature uses many names for one organism: papers on *Yarrowia lipolytica* were long published as *Candida lipolytica*. The lookup finds every name NCBI Taxonomy lists for an organism, and every name PubChem lists for a product (without registry codes), then writes each source's query for you.",
          "The queries are a starting point: they fill the fields of the scope form, where you can edit them before saving.",
        ],
        howTos: [
          {
            title: "How to write a scope's queries from an organism",
            needs: STEWARD,
            steps: [
              "In the new-scope form, type at least three letters of the organism under **Organism**.",
              "Pick the right organism from the suggestions. Its names appear as ticked boxes.",
              "Untick any name the literature you want does not use.",
              "Optionally do the same under **Product**.",
              "Select **Write the source queries**. Each source's query is filled in.",
            ],
            note: "If the lookup service does not answer, write the queries by hand: nothing else depends on it.",
          },
        ],
      },
      {
        id: "discovery",
        statuses: ["discovery_run", "source_outcome"],
        title: "Discovery runs",
        about: [
          "A discovery run searches every source of an approved scope and records what each one returned. While it runs, each source shows its outcome and how many records it has seen.",
          "Freezing a run turns what it found into candidates for review. If a required source did not finish, the run is degraded: you can freeze it anyway, and the gap is recorded.",
        ],
        howTos: [
          {
            title: "How to search the sources",
            needs: STEWARD,
            steps: [
              "On an approved scope, select **Start discovery**.",
              "Follow the run under **Discovery runs**: each source's outcome, records seen and declared total.",
            ],
          },
          {
            title: "How to freeze a run",
            needs: STEWARD,
            steps: [
              "When the sources have answered, select **Freeze** on the run.",
              "If the run is degraded, first select **Retry this source** beside the source that failed: it fetches again from where it stopped. Only if it cannot finish, select **Freeze, accepting the gap** and confirm.",
            ],
            note: "Only freeze a degraded run when you know why a source fell short: the release will record that it was accepted.",
          },
        ],
      },
      {
        id: "identity",
        statuses: ["duplicate_reason", "duplicate_status", "identity"],
        title: "Duplicates and identity conflicts",
        about: [
          "Different sources often describe the same paper. They are merged automatically only on strong identifiers (DOI, PMID, PMCID). Records that only look alike, by title, year and first author, are proposed as pairs for a person to decide, because titles alone are not reliable. A pair leaves the queue once it is merged or marked as two different papers.",
          "Each list on Collections reads the same way: **Search** narrows what the list shows, **Bulk action** acts on exactly what the search found, then the list. Here the list has two views. **Pairs to review**: merge by rule first, then the rest by hand. **Identity conflicts**: papers whose identifiers contradict another paper's, shown with that paper and why; they cannot enter a release until settled.",
        ],
        howTos: [
          {
            title: "How to merge many duplicates at once",
            needs: STEWARD,
            steps: [
              "Under **Search**, narrow the pairs if you want (words in either title, similarity, years, first authors). **A year is missing** and **An author is missing** find the pairs a guard cannot judge. **Merge by rule** acts only on the pairs the search found.",
              "Under **Bulk action**, set **Title similarity at least**. Start at 1.00: identical titles.",
              "Keep the guards on unless you have a reason: **Same year**, **First authors do not differ**, **Not two different DOIs** (a preprint and its article, or an article and its dataset, are related publications, not duplicates), and **Skip titles in more than 3 pairs** (titles such as Editorial or Correction pair with everything).",
              "Select **Preview**. It says how many papers the rule merges, and how many pairs each guard skips, with examples. Open the examples and adjust the rule until the skipped pairs look right to skip.",
              "Select **Merge N papers** and confirm. Each merge keeps the paper with more identifiers and is recorded with the rule.",
              "If you judge a group of skipped pairs to be duplicates after all, open it and select **Merge these N pairs anyway**. They are checked again with only that guard off, and the confirmation says how many merge and how many stay skipped for another reason. These merges are recorded as overriding the guard.",
              "Lower the threshold a step, preview again, and repeat while the previews still look right.",
            ],
            note: "A merge is not undone automatically. Previews change nothing, so preview as often as you like.",
          },
          {
            title: "How to decide one pair",
            needs: "Reviewers, data stewards and admins.",
            steps: [
              "Under **Pairs to review**, compare the two papers side by side. Narrow the list with the **Search**.",
              "Select **Merge** if they are the same paper, or **Not the same** if they are not. Either way the pair leaves the queue, and no rule will merge a pair marked **Not the same**.",
            ],
          },
          {
            title: "How to settle identity conflicts",
            needs: "Reviewers, data stewards and admins.",
            steps: [
              "Select the **Identity conflicts** tab. Each paper is shown with its identifiers, the other paper involved, and why: a source record named identifiers both hold, or a source gave it an identifier the other already holds.",
              "If the two are one paper, select **Same paper: merge**.",
              "If they are different papers, select **Keep separate**: the paper is marked resolved, its identifiers where they are now.",
              "To settle many: **Search** by title words and check the list. Under **Bulk action**, select **Merge each of the N pairs into one paper** if they are all the same paper, or **Keep all N separate** if they are all different papers, and confirm. Settle the exceptions one at a time first.",
            ],
            note: "Every decision is recorded with who made it. A conflicted paper cannot enter a release until it is settled.",
          },
        ],
      },
      {
        id: "candidates",
        statuses: ["relevance", "retraction"],
        title: "Candidates",
        about: [
          "Candidates are the papers discovery found, each with the fields the sources agreed on. Including a candidate puts it in the collection and plans the acquisition of its full text; excluding it records that it is out of scope.",
          "The filters narrow the list, and they are also what **Include all**, **Mark uncertain all** and **Exclude all** act on: what the list shows is exactly what a bulk decision changes.",
        ],
        howTos: [
          {
            title: "How to include or exclude many candidates at once",
            needs: STEWARD,
            steps: [
              "Under **Candidates**, set the filters: words the title must have or must not have (tick **Look for the words in the abstract and subject terms too** to search more than the title), subject terms, journal, years, kind, the source that found it, its **Language**, and whether it has an abstract. Select **Apply filters**.",
              "Check the count and page through a few results.",
              "Select **Include all**, **Mark uncertain all** or **Exclude all**. The confirmation shows how many will change and some of them.",
              "Confirm. Each decision is recorded with the filter that made it.",
            ],
            note: "**Leave candidates already decided as they are** is on by default, so a broad rule never overrides a decision someone made one by one. Turn it off only to correct an earlier rule.",
          },
          {
            title: "How to leave out papers not written in English",
            needs: STEWARD,
            steps: [
              "Under **Candidates**, choose **Language** › **Not English (language known)**. Papers whose language no source recorded and the title does not show stay out of the list.",
              "Page through to check them, then select **Exclude all** and confirm.",
              "To catch the rest, choose **Unknown** and look through them: those are papers with no recorded language and a title too short or too technical to tell.",
            ],
            note: "A language is the one a source recorded (PubMed, Europe PMC, Crossref or OpenAlex) or, when none did, the one the title and abstract are written in; a candidate shows “read from the title” when it was detected. Papers found before discovery kept languages get them when the scope's discovery is run again.",
          },
          {
            title: "How to decide whether a paper belongs",
            needs: STEWARD,
            steps: [
              "Under **Candidates**, read the paper's details. Open **which sources asserted these fields** to see where each value came from.",
              "Select **Include** or **Exclude**.",
            ],
          },
        ],
      },
      {
        id: "acquisition",
        statuses: ["acquisition", "acquisition_outcome"],
        title: "Acquisition queue",
        about: [
          "Every included paper gets an acquisition plan: the routes tried to fetch its full text, open repositories first. A plan is made after a discovery run, and again whenever papers are included, one at a time, by filter or by the scope's rules. When no permitted route returns the paper, the plan waits for a person, who can upload a copy the lab is entitled to. Open routes are tried only for papers whose licence permits keeping a copy (Creative Commons or public domain); a paper with no known licence can only be uploaded.",
          "An uploaded copy goes through the same integrity, malware, identity and rights checks as an automatic download, and the paper then continues to parsing. A file is taken to be its paper when it names the paper's DOI, PMID or PMCID, or its full title (five words or more, word for word); a file that also carries a preprint server's DOI (bioRxiv, Research Square, arXiv and others) is kept as the paper's **preprint version**, marked so in the queue. A paper is in a release, and so can be asked about, only once its full text is parsed: an abstract alone is not enough.",
        ],
        howTos: [
          {
            title: "How to fetch included papers that were never fetched",
            needs: STEWARD,
            steps: [
              "Under **Acquisition queue**, select **Fetch included papers**.",
              "The sweep is queued and runs in the background: on a corpus of tens of thousands it reads every waiting fetch and takes a few minutes. The message says it is queued, then says what it did once it finishes. It carries on if you leave the page; **Collection progress** shows how far it has got.",
              "Every included paper without a plan is planned, and every fetch that is waiting or ran out of retries, and still has an open route, is tried again. The message says how many were queued and how many can only come from an upload.",
            ],
            note: "Pressing it again plans only papers included since; retries fetches that ran out of retries on a fault or that a source never answered (rate-limited or down); checks again, without fetching, a stored file an older identity rule could not tie to its paper; gives the open routes to an upload-only paper once discovery records an open licence for it (after a later run, say); and checks degraded documents against the **Parse quality** limits. A paper every source already answered stays waiting for a person, so the same sources are not asked the same question again; upload it instead.",
          },
          {
            title: "How to download a list of papers to fetch by hand",
            steps: [
              "Under **Acquisition queue** › **Search**, narrow the plans. It has the **Candidates** search's paper fields (title words, subject terms, journal, years, kind, source, language, abstract), an **Identifier has** field for a DOI or PMCID, and **Status** and **Last answer** in place of relevance and identity: for example **Status** assisted for the papers waiting for an upload. Select **Search**.",
              "Under **Bulk action**, select **One CSV**, or **A zip of CSVs, 100 papers each** to share the work out or do a batch at a time.",
              "Open each row's **url** (the DOI's link, else PubMed Central's or PubMed's) and download the paper where the lab is entitled to.",
              "Upload what you found from the queue, one by one or with **Import many PDFs at once**.",
            ],
            note: "The download holds every plan the search finds, not only the page on screen. Each row also has **last_tried_url**, where the last fetch looked (often the PDF itself), and the **plan_id**, which says which plan a file belongs to. A title that starts like a spreadsheet formula is prefixed with an apostrophe.",
          },
          {
            title: "How to upload a paper the system could not fetch",
            needs: STEWARD,
            steps: [
              "Under **Acquisition queue**, find a plan marked assisted or failed and select **Upload an authorised copy**. The form opens under that paper.",
              "Check the **Access basis** (for example an institutional subscription).",
              "In **Attestation**, say how the copy was obtained.",
              "Choose the file and select **Upload**.",
            ],
          },
        ],
      },
      {
        id: "abstracts",
        title: "Abstracts for papers without full text",
        about: [
          "Most included papers cannot be fetched automatically, and a paper with no full text is not in Ask. **Abstracts for papers without full text** lets a paper's abstract stand in for it: the plan is marked **partial**, the abstract goes into the next release, and every Ask source taken from an abstract is marked **abstract only**, in the sources and in the answer itself. No values are extracted from abstracts.",
          "It is off until a data steward switches it on, and the switch records who did and when: indexing and quoting abstracts of papers whose licence does not let the lab keep a copy is a rights decision. Switched off, the next release leaves the abstracts out. An uploaded full text always takes the abstract's place.",
        ],
        howTos: [
          {
            title: "How to use abstracts for papers that could not be fetched",
            needs: STEWARD,
            steps: [
              "On **Collections**, open **Collection settings** › **Abstracts for papers without full text**. It says how many papers could use their abstract.",
              "Tick **Use abstracts in place of full texts that could not be fetched** and confirm. Their abstracts are turned into documents and parsed.",
              "Make a new release under **Releases**: it includes them, marked as abstracts.",
              "Later, after more fetches fail, select **Use abstracts for N more**.",
            ],
            note: "To replace an abstract with the full text, upload the paper from the **Acquisition queue** (its plan is marked partial); the next release uses the full text.",
          },
        ],
      },
      {
        id: "parse-quality",
        title: "Parse quality",
        about: [
          "A parsed document that misses a quality limit is **degraded**: it is not extracted or released. Two limits decide most of them, and both are judgement calls about a collection: how many paragraphs may repeat (running heads, page furniture), and whether the reference list must come out separate from the main text. **Parse quality**, under **Collection settings** on the Collections page, lists why documents are degraded, shows each format's default (PDF and XML), and lets a steward set both. Every change is recorded with who made it.",
          "New parses use the limits at once. Documents already degraded are checked again when you next press **Fetch included papers**, from what their parse measured, without parsing them again; one that now passes goes on to extraction. Tightening a limit never takes out a document already accepted.",
        ],
        howTos: [
          {
            title: "How to let more degraded documents through",
            needs: STEWARD,
            steps: [
              "Under **Parse quality**, read why documents are degraded.",
              "Raise **Repeated paragraphs allowed**, or set **Reference list must be separated** to No, and select **Save limits**.",
              "Under **Acquisition queue**, press **Fetch included papers**. Its message says how many degraded documents now pass.",
            ],
            note: "Leave the share empty to keep each format's own default.",
          },
        ],
      },
      {
        id: "bulk-import",
        statuses: ["bulk_import"],
        title: "Importing many PDFs",
        about: [
          "When you have many papers as PDFs, drop them together. Each file is matched to the acquisition waiting for it by a DOI, PMID or PMCID in its file name or on its first page — never by title — and imported through the same checks as a single upload.",
          "A file that matches nothing, or could belong to more than one paper, is listed for you to assign by hand. The files are sent a few at a time, so a large drop is fine; a file that does not get through (too large for the server, or the server failed on it) is marked **failed** with the reason, and the rest carry on.",
        ],
        howTos: [
          {
            title: "How to import a folder of PDFs",
            needs: STEWARD,
            steps: [
              "Under **Acquisition queue** › **Bulk action**, open **Import many PDFs at once**, and drop the files or choose them.",
              "Fill in the **Access basis** and an **Attestation** that applies to every file.",
              "Select **Check matches** to see what would happen. Nothing is stored yet.",
              "Select **Import the N matched** to import only the files the check matched, or **Import** to send them all again.",
              "For any file marked unmatched or ambiguous, choose its acquisition from **Assign to a waiting acquisition**.",
            ],
            note: "Naming files after their DOI (with _ instead of /, for example 10.1234_abc.pdf) gives the surest match. A file marked failed as too large is over the server's upload limit (50 MB on the lab server): compress it, or ask the operator to raise the limit.",
          },
        ],
      },
    ],
  },
  {
    id: "progress",
    title: "Collection progress",
    href: "/progress",
    icon: "progress",
    anyOf: ["manage_scope"],
    audience: "Data stewards and admins.",
    summary: "See how far the collection has got before publication, stage by stage, and why papers are held up.",
    sections: [
      {
        id: "reading",
        title: "Reading the page",
        about: [
          "**Analytics** describes the release Ask serves. **Collection progress** describes the work behind it: every paper found, whether or not it has reached a release. The first panel follows papers from found to included, planned for fetching, fetched, parsed, extracted and in the release Ask serves, each as a count and a share of everything found.",
          "The panels below say why the rest have not got further: what each source found and what merged; how papers were screened and how many have an abstract; why papers wait for a person rather than being fetched (no open licence, a sign-in page, a rate limit) and how fetched files were tied to their paper; why documents are degraded; and what was found, fetched and parsed each day. Every count is over the whole workspace and is recounted each minute.",
        ],
        howTos: [
          {
            title: "How to find what to do next",
            needs: STEWARD,
            steps: [
              "Find the first step in **How far papers have got** where the count falls sharply.",
              "Read the panel for that step: it says why. Rate limits clear on the next press of **Fetch included papers**; papers with no open licence need an upload; degraded documents may pass with adjusted **Parse quality** limits.",
              "Act on Collections, then come back to see the counts move.",
            ],
          },
        ],
      },
      {
        id: "sites",
        title: "Publisher sites",
        about: [
          "Full text is fetched from many publisher sites, and each is paced on its own: one request at a time, a couple of seconds apart, shared by every worker. A site that slows us down or puts up a bot check rests, five minutes the first time and twice as long each time in a row (up to a day), while papers on other sites are fetched. Its papers wait for it without using up their tries, and a success clears its record.",
          "**Publisher sites** lists the sites that refused most: how many papers each gave, how often it slowed us down, blocked us or showed a sign-in page, and until when it rests. A site that refuses six times in a row is taken to block automated downloads while it rests, and its papers go to a person.",
        ],
        howTos: [
          {
            title: "How to see which publishers are refusing",
            needs: STEWARD,
            steps: [
              "Open **Collection progress** and read **Publisher sites**, sorted by the column you need.",
              "A site that mostly **slowed us down** is resting and will be asked again by itself; press **Fetch included papers** after it rests to queue papers that ran out of tries.",
              "A site that is **blocked** or shows a **sign-in page** will not give its papers automatically: upload them, or ask the library whether that publisher offers a text-mining licence.",
            ],
          },
        ],
      },
    ],
  },
  {
    id: "fetch-report",
    title: "Fetch report",
    href: "/fetch-report",
    icon: "progress",
    anyOf: ["manage_scope"],
    audience: "Data stewards and admins.",
    summary: "See where every included paper's full text stands, why, and what can be done about it.",
    sections: [
      {
        id: "reading",
        title: "Reading the report",
        statuses: ["acquisition", "acquisition_outcome"],
        about: [
          "Every included paper has a fetch plan, and every plan has a status. The report has one panel per status: what it means, where it leaves the paper in **Ask** (full text, abstract only, or nothing), and **why** its papers are there: the latest answer their sources gave, the sites that gave it, what those sites said (links and numbers taken out, so alike reasons count together), and **what can be done**.",
          "Above the panels, **What Ask can use** counts papers by what Ask reads of them, and **Worth a press of Fetch included papers** says what the next press would change. Below them, **Publishers** lists, by DOI prefix, who publishes the papers still without a full text: where uploads would help most.",
        ],
        terms: [
          {
            term: "Planned, stale",
            meaning:
              "A plan still reading \"planned\" though its fetch has finished. The next press of Fetch included papers asks it again, quickly, and marks it for what it has.",
          },
          {
            term: "Europe PMC, not asked",
            meaning:
              "A paper without a usable full text that the current fetcher has not asked of Europe PMC. It finds the paper by its DOI or PMID and fetches its open full text, with the licence it is under.",
          },
          {
            term: "Earlier version of the fetcher",
            meaning:
              "The answer came from a fetcher that lacked some of today's routes. Fetch included papers asks those papers again.",
          },
          {
            term: "No DOI or PMID",
            meaning: "No source can be asked for such a paper: only an upload can bring it in.",
          },
        ],
        howTos: [
          {
            title: "How to get more papers into Ask",
            needs: STEWARD,
            steps: [
              "If **Worth a press of Fetch included papers** shows, press **Fetch included papers** and let it run: each site is asked at its own pace, so a large queue takes hours.",
              "Read **Waiting for an upload** first: papers there without an abstract are not in Ask at all.",
              "Use **Publishers** to see whose papers to gather, then upload them with **Import many PDFs at once** on **Collections**.",
              "Come back to the report to see the counts move.",
            ],
          },
        ],
      },
      {
        id: "downloads",
        title: "Downloading the papers behind a count",
        about: [
          "Every count on this page downloads as a spreadsheet, the same export the queue on **Collections** offers. A status panel takes every paper in that status, and a **why** row inside it takes the papers in that status whose sources last gave that answer. The figures that cut across statuses take theirs too: each tile under **What Ask can use**, each line under **Worth a press of Fetch included papers**, and each publisher's row. Every one covers the whole workspace, not the part of the panel you can see.",
          "Each row carries the paper's DOI, PubMed and PubMed Central links, where the last fetch looked, and its **plan id**, so a copy found by hand is uploaded against the right paper. **One CSV** is the whole group in one file; **A zip of CSVs, 100 papers each** splits it into numbered files, to share out or work through a batch at a time.",
        ],
        howTos: [
          {
            title: "How to share out the fetching left to do by hand",
            needs: STEWARD,
            steps: [
              "Open the panel whose papers you want, for example **Waiting for an upload** — or one **why** row inside it, such as the papers whose publisher forbids automated downloads.",
              "Select **One CSV** for the whole group, or **A zip of CSVs, 100 papers each** to give one file to each person.",
              "Work from the links in each row: the DOI, PubMed and PubMed Central columns open the paper where a copy might be.",
              "Upload what you find with **Import many PDFs at once** on **Collections**: it matches each file to its paper, and the **plan id** column says which paper a row is for.",
            ],
            note: "A download is taken as the page last counted it. Press Fetch included papers first if the counts are stale, and download once it has settled.",
          },
          {
            title: "How to ask a library or a publisher for what is still missing",
            needs: STEWARD,
            steps: [
              "Open **Publishers of papers still without a full text**: each row is one publisher, by the DOI prefix its papers are registered under, and counts only the papers that still have no full text.",
              "Download the row for the publisher you are approaching. The papers already fetched from them are not in it, so the list is only what you still need.",
              "Send it to your library as the request, or use it against a subscription you already hold; a licensed copy is archived and never goes into Ask.",
              "For the whole picture instead of one publisher, download **Nothing** under **What Ask can use**: those are the papers with no full text and no abstract either, which Ask cannot read at all.",
            ],
            note: "A publisher's row needs a DOI. Papers with neither a DOI nor a PMID are counted in their status panel and in What Ask can use, but belong to no publisher row.",
          },
        ],
      },
    ],
  },
  {
    id: "review",
    title: "Review",
    href: "/review",
    icon: "review",
    anyOf: ["review_claims", "review_parse"],
    audience: "Reviewers, data stewards and admins.",
    summary: "Check each value extraction proposed against its evidence, and accept, correct or reject it.",
    sections: [
      {
        id: "claim-review",
        statuses: ["claim_validation", "abstention", "proposal_source"],
        title: "Reviewing extracted claims",
        about: [
          "Extraction proposes values — a lipid yield, a temperature — each with the exact passage it came from and any issues automatic validation found. Nothing proposed is a finding until a person reviews it: only reviewed claims enter a release.",
          "Accept a value only when its evidence supports it exactly, including the unit and the basis. A proposal that failed validation cannot be accepted; correct it or reject it.",
        ],
        howTos: [
          {
            title: "How to review a proposed value",
            needs: "Reviewers, data stewards and admins.",
            steps: [
              "Read the value, its evidence passage and any validation issues.",
              "If it is right, select **Accept**.",
              "If the evidence supports a different value, type it in the **corrected value** field and select **Correct**.",
              "If it is wrong, select **Reject**; if you cannot decide yet, select **Defer**.",
            ],
            note: "Untick **show proposals that failed validation** to see only the proposals that can be accepted.",
          },
        ],
      },
      {
        id: "correction-rate",
        title: "Correction rate by predicate",
        about: [
          "The table at the bottom shows, for each kind of value, how often reviewers had to correct what extraction proposed. A high rate marks a value that deserves a second reviewer or a clearer template.",
        ],
        howTos: [
          {
            title: "How to find the values extraction gets wrong most",
            steps: ["Scroll to **Correction rate by predicate**. The most-corrected values are at the top."],
          },
        ],
      },
    ],
  },
  {
    id: "datasheets",
    title: "Datasheets",
    href: "/datasheets",
    icon: "datasheets",
    anyOf: ["run_extraction"],
    audience: STEWARD,
    summary: "Say what to extract, run extraction, estimate its cost, and download the working sheet.",
    sections: [
      {
        id: "templates",
        statuses: ["approval"],
        title: "Templates",
        about: [
          "A template says what to extract from each paper: its targets (for example strain and lipid yield), what kind of value each is, its unit, and where it usually appears. Nothing is extracted until a template is approved.",
          "A registered version never changes. To change a template, register it again with a new semantic_version and approve that one; claims already extracted keep the version that produced them.",
        ],
        howTos: [
          {
            title: "How to add and approve a template",
            needs: STEWARD,
            steps: [
              "Select **Add template**.",
              "Upload a YAML or JSON file, paste it, or select **Start from an example**.",
              "Select **Register**. The template is saved as a draft.",
              "Select **Approve** on it. Extraction now uses it.",
            ],
          },
        ],
      },
      {
        id: "extract",
        statuses: ["extraction_run"],
        title: "Extracting, and what it will cost",
        about: [
          "Extraction runs by itself after each paper is parsed. **Run** covers the papers parsed before the template was approved; **Re-run all** extracts every paper again, for example after a model change. Unchanged inputs reuse their earlier result at no cost.",
          "**Estimate** says how many papers would be extracted and roughly how many tokens it would use, priced at the configured rates.",
        ],
        howTos: [
          {
            title: "How to estimate and run extraction",
            needs: STEWARD,
            steps: [
              "Under **Extract**, choose the **Template**.",
              "Select **Estimate** and read the number of papers and tokens.",
              "Select **Run**.",
              "Follow the run under **Runs**; select **Cancel** to stop the tasks not yet started.",
            ],
          },
        ],
      },
      {
        id: "working-sheet",
        title: "The working sheet",
        about: [
          "The working sheet shows every current proposal for the chosen template, one row per paper and experiment, reviewed or not, 50 rows at a time. It is for the people building the datasheet: unreviewed values are proposals, not findings. Its search looks through every row; the CSV downloads are always the whole sheet.",
          "The citable datasheet is the wide-form spreadsheet in a release's export package (see Releases).",
        ],
        howTos: [
          {
            title: "How to download the working sheet",
            needs: STEWARD,
            steps: [
              "Choose the **Template** under **Extract**.",
              "Under **Working sheet**, select **Wide CSV** (one row per experiment) or **Long CSV** (one row per value).",
            ],
          },
        ],
      },
    ],
  },
  {
    id: "answer-reviews",
    title: "Answer reviews",
    href: "/answer-reviews",
    icon: "answer-reviews",
    anyOf: ["review_claims"],
    audience: "Reviewers, data stewards and admins.",
    summary: "Grade the answers an evaluation run produced, on the review form.",
    sections: [
      {
        id: "grading",
        statuses: ["answer_review"],
        title: "Grading assigned answers",
        about: [
          "Automatic metrics measure whether citations are valid and numbers are backed; they cannot judge whether an answer is right. When an evaluator assigns you answers from an evaluation run, they appear here with the question, the answer and what was measured.",
          "Your grades are kept beside the automatic metrics and summarised for the run. You can update a review after submitting it.",
        ],
        howTos: [
          {
            title: "How to grade an answer",
            needs: "Answers assigned to you.",
            steps: [
              "Read the **Question** and the **Answer**.",
              "Give each score from 1 to 5; **correctness** is required.",
              "Tick any **Issues** you saw, such as hallucination or corpus gap.",
              "Optionally give **Your confidence**, a **Comment** and a **Suggested answer**.",
              "Select **Submit review**.",
            ],
          },
        ],
      },
    ],
  },
  {
    id: "releases",
    title: "Releases",
    href: "/releases",
    icon: "releases",
    anyOf: ["manage_release", "approve_release", "export"],
    audience: STEWARD,
    summary: "Turn reviewed material into a published release, roll back, and export datasheets.",
    sections: [
      {
        id: "making",
        statuses: ["release"],
        title: "Drafting, validating and approving",
        about: [
          "A release is a frozen, citable snapshot of the collection: its papers, their parsed texts and the reviewed claims. Ask answers only from the release being served, so nothing changes under a reader's feet. Each one lists the collections it was drawn from — those that actually put a paper in it, under the names they carry now — so a row says which literature it covers and not only a name and a date; it lists only the collections you may read, and says when it drew from more. A release drafted before releases recorded this carries none, and cannot be given them — it is published, so a correction would be a new release — so it is named from the papers it holds instead, marked *worked out from its papers*.",
          "A draft is validated against its gates (for example, every claim reviewed). Passing them makes it **validated**, not approved: a person approves it with **Approve and index**, which records who approved it and builds the search index. A release can be deleted until it is published: a draft, validated or rejected one, and an approved one that was never published (its search index goes with it). Once published it is what answers cite, so it stays; withdraw it instead.",
        ],
        howTos: [
          {
            title: "How to make a new release",
            needs: STEWARD,
            steps: [
              "Select **Draft from approved material**.",
              "Select **Validate** on the draft and read its gate results.",
              "When the gates pass it shows as validated. Select **Approve and index** to approve it.",
            ],
            note: "A release never changes. To bring in papers that became ready since, draft a new one: it takes every included paper that is ready now. Papers still waiting for a fetch, an upload or a decision stay where they are and carry on.",
          },
          {
            title: "How to see what a new release changes",
            needs: STEWARD,
            steps: [
              "Select **Draft from approved material**. The message says how many papers it adds, changes and removes since the release being served.",
              "Later, open **What changed since…** under the release to list those papers, with why each removed one left.",
            ],
            note: "A paper drops out when it was merged into another, is no longer included, or no longer has usable text.",
          },
          {
            title: "How to finish a release whose index failed its check",
            needs: STEWARD,
            steps: [
              "If the release shows **projection_membership=fail**, select **Rebuild index**.",
              "Wait while it indexes again. This takes about as long as the first indexing; what is already stored is kept.",
              "When the check passes, select **Publish**.",
            ],
            note: "If indexing failed outright, the release shows no such check: retry its task under **Dead letters** on Operations instead.",
          },
        ],
      },
      {
        id: "publishing",
        title: "Publishing and required benchmarks",
        about: [
          "Publishing makes a release the one Ask and Analytics serve. It is offered once the release is approved, its gates pass and its index is ready. **Serving aliases** names the release each alias points at, and the collections behind it, so you can see what Ask is answering from now and what it answered from before.",
          "If benchmarks are required for publishing (set on Evaluation), the release must have a passing run of each. An admin can publish anyway by giving a reason, which is recorded in the audit log.",
        ],
        howTos: [
          {
            title: "How to publish a release",
            needs: STEWARD,
            steps: [
              "Check the required-benchmark chips on the release: each should say pass.",
              "Select **Publish**.",
            ],
            note: "If publishing is refused for a missing benchmark, run that benchmark on Evaluation. An admin can instead select **Publish anyway (admin)** and give a reason; for anyone else it is refused.",
          },
          {
            title: "How to roll back to the previous release",
            needs: STEWARD,
            steps: ["Under **Serving aliases**, select **Roll back**."],
          },
        ],
      },
      {
        id: "exports",
        title: "Exports and the datasheet",
        about: [
          "An export package holds a release's papers, claims and evidence in documented files, including the wide-form datasheet as a spreadsheet. It is the citable form of the datasheet.",
        ],
        howTos: [
          {
            title: "How to download a release's datasheet",
            needs: "Members who may export.",
            steps: [
              "Select **Build export** on the release.",
              "Select **Download everything (.zip)**, or a single file such as **wide-form.xlsx**.",
            ],
          },
        ],
      },
    ],
  },
  {
    id: "evaluation",
    title: "Evaluation",
    href: "/evaluation",
    icon: "evaluation",
    anyOf: ["run_evaluation", "write_benchmarks"],
    audience: "Data stewards and admins run evaluations; reviewers may also write benchmarks.",
    summary: "Write benchmarks, measure a release with them, compare runs, turn Ask feedback into questions, and review answers by hand.",
    sections: [
      {
        id: "benchmarks",
        statuses: ["benchmark_kind", "benchmark_sensitivity"],
        title: "Benchmarks",
        about: [
          "A benchmark is a set of questions with what a good result looks like: for retrieval, the papers that should be found; for generation, questions whose answers are checked; for policy, probes that must not see restricted material.",
          "A registered version never changes. To correct a gold answer, edit the benchmark and register the edit as the next version. Reviewers may write benchmarks too; running them is for data stewards and admins.",
        ],
        howTos: [
          {
            title: "How to write a benchmark",
            needs: "Reviewers, data stewards and admins.",
            steps: [
              "Under **Benchmarks**, select **Write one**.",
              "Give it a **Benchmark id**, a **Kind** and a **Description**.",
              "For each question, type the **Question**. For retrieval, find each paper that answers it under **Papers that answer it**: type words from its title or its DOI, PMID or PMCID, and select **Add**. Select **Add a question** for more.",
              "Set the **Thresholds** a run must reach: pick a metric from the list and give its value.",
              "Select **Register**.",
            ],
            note: "A paper the collection does not hold can still be added by its identifier; a run counts it as a miss. To load a file instead, select **Load a file** and upload or paste it.",
          },
          {
            title: "How to change a benchmark",
            needs: "Reviewers, data stewards and admins.",
            steps: [
              "Select **Edit as new version** on the benchmark. The next version number is filled in.",
              "Make your changes and select **Register**.",
            ],
          },
        ],
      },
      {
        id: "fields-and-metrics",
        title: "Benchmark fields and metrics",
        about: [
          "Every field of the benchmark form has an info button that says what to enter; they are listed here with the metrics a threshold can name. A threshold is a metric and a value from 0 to 1, and a run passes it when the metric is at least the value.",
          "Ask gives the model the first 8 passages unless the installation is set otherwise (the form's metric list shows its number), so a retrieval run reports recall@8 and ndcg@8. A threshold may name any other depth, such as recall@5, and the run measures it there. A threshold naming something a run does not measure fails, and the run says why.",
        ],
        howTos: [
          {
            title: "How to choose a threshold",
            needs: "Reviewers, data stewards and admins.",
            steps: [
              "Run the benchmark once without thresholds, or with low ones, against the release being served.",
              "Read each metric under **Runs**: that is today's level.",
              "Set each threshold a little below today's level, so a run fails when a new release is worse, not when it is the same.",
              "Register the thresholds as the benchmark's next version.",
            ],
            note: "Use recall@n for whether the right papers are found at all, ndcg@n or mrr for whether they come first.",
          },
        ],
        terms: [
          ...Object.entries(BENCHMARK_FIELDS).map(([term, meaning]) => ({ term, meaning })),
          ...METRIC_TERMS,
        ],
      },
      {
        id: "runs",
        statuses: ["evaluation_run"],
        title: "Running and comparing",
        about: [
          "A run measures one release with one benchmark, on the evaluation worker and with your access. Its verdict is passed or failed gates, with every metric and, under **Details**, each question's result.",
          "Comparing two runs of the same benchmark shows how each metric changed and which questions moved, which is how you see whether a new release is better.",
        ],
        howTos: [
          {
            title: "How to evaluate a release",
            needs: "The release approved and indexed.",
            steps: [
              "Under **Run an evaluation**, choose the **Benchmark** and the **Release**.",
              "Select **Run**. The run is queued and the page updates when it finishes.",
              "Select **Details** on the run to see its gates and per-question results; **Cancel** stops a queued run.",
            ],
          },
          {
            title: "How to compare two runs",
            steps: [
              "Tick the two finished runs.",
              "Select **Compare selected**. Read the change in each metric and the questions that changed.",
            ],
          },
        ],
      },
      {
        id: "feedback",
        title: "Feedback from Ask",
        about: [
          "When a member rates an Ask answer, that question and answer are shared here, without their name; every read of the list is recorded in the audit log. An answer rated not useful is the best start of a benchmark question: someone needed it answered and the answer fell short. A run's result never blocks publishing; it informs whoever approves a release.",
        ],
        howTos: [
          {
            title: "How to turn feedback into a benchmark question",
            needs: "Data stewards and admins.",
            steps: [
              "Under **Feedback from Ask**, read the question, the comment and the papers the answer cited; **Read the answer** shows it.",
              "Under **Add to**, choose a new benchmark or an existing one (as its next version), then select **Make it a question**.",
              "In the form, check the proposed papers: remove wrong ones and find the right ones. Then select **Register**.",
            ],
            note: "Untick **Not useful only** to see answers rated useful too.",
          },
        ],
      },
      {
        id: "human-review",
        title: "Human review of answers",
        about: [
          "For a generation run, you can have reviewers grade a sample of the answers. The sample is stable for a run, so asking again assigns the next answers rather than the same ones. The run's details then show how many are graded, the average of each score and the issues flagged.",
        ],
        howTos: [
          {
            title: "How to have answers graded",
            needs: "A finished generation run, and members with the reviewer role.",
            steps: [
              "Select **Details** on the run.",
              "Under **Human review**, tick the reviewers.",
              "Set how many answers to sample and select **Assign answers**.",
              "Reviewers grade them on **Answer reviews**.",
            ],
          },
        ],
      },
    ],
  },
  {
    id: "members",
    title: "Members",
    href: "/members",
    icon: "members",
    anyOf: ["manage_members"],
    audience: "Admins.",
    summary: "Invite people, set roles and token limits, suspend access, and read members' chats.",
    sections: [
      {
        id: "inviting",
        statuses: ["invitation"],
        title: "Inviting people",
        about: [
          "People join by invitation only, by link or by temporary password. Creating an invitation shows the link or password once, with an email to send it in from your own address: the app does not send email. If a link is lost, invite the address again, which also cancels the earlier one.",
          "A temporary password works once, on the sign-in page, and then asks the person to choose their own. It expires like a link. If it runs out or is lost, select **New password** on its row under **Invitations**: the new one lasts as long as the first and the old one stops working. An address that already has an account is sent a link instead.",
        ],
        howTos: [
          {
            title: "How to invite someone",
            needs: "Admins.",
            steps: [
              "Under **Invite someone**, enter their **Email**, choose a **Role**, and set **Valid for (days)**.",
              "To send a password instead of a link, tick **Give a temporary password instead of a link**.",
              "Select **Create link** (or **Create temporary password**).",
              "Check the drafted email under **Email to send**, change it if you like, then select **Open in email app**, or copy the subject and message into your own email.",
            ],
            note: "Open invitations are listed under **Invitations**; select **Revoke** to cancel one.",
          },
          {
            title: "How to give someone a new temporary password",
            needs: "Admins.",
            steps: [
              "Under **Invitations**, find their row, which says **By temporary password**.",
              "Select **New password**.",
              "Send the new password with the drafted email.",
            ],
            note: "Offered until they have used one; after that they have a password of their own.",
          },
          {
            title: "How to change the invitation email",
            needs: "Admins.",
            steps: [
              "Open **Invitation email** at the bottom of **Members**.",
              "Choose **Link** or **Temporary password**: each kind of invitation has its own email.",
              "Edit the **Subject template** and **Message template**. Words in braces, such as {link}, are filled in for each person; the list beside the message says what each one becomes.",
              "Open **Preview, with example values** to check it, then select **Save wording**.",
            ],
            note: "The link email must contain {link} and the temporary password email {password}. **Restore the product's wording** goes back to the original. You can still change each email before sending it.",
          },
        ],
      },
      {
        id: "managing",
        statuses: ["membership"],
        title: "Roles, suspension and signing out",
        about: [
          "Each member's role is chosen from the list in their row and takes effect on their next action. Suspending someone signs them out everywhere at once and stops them signing in until reinstated; **Sign out everywhere** ends their sessions without changing their access.",
          "Nobody can change their own role or suspend themselves, and only an admin can make someone an admin, so a workspace always keeps an admin.",
        ],
        howTos: [
          {
            title: "How to change a member's role",
            needs: "Admins.",
            steps: ["In the member's row, choose the new role from the **Role** list."],
          },
          {
            title: "How to suspend or reinstate a member",
            needs: "Admins.",
            steps: [
              "Select **Suspend** in their row and confirm.",
              "To restore access, select **Reinstate**.",
            ],
          },
        ],
      },
      {
        id: "usage",
        title: "Usage and token limits",
        about: [
          "The tiles show the workspace at a glance: active members, questions asked, tokens used, and members at their limit. Each row shows the member's tokens used against their limit.",
          "Every member has the installation's default limit unless you set one for them.",
        ],
        howTos: [
          {
            title: "How to change a member's token limit",
            needs: "Admins.",
            steps: [
              "Select **Change limit** in their row.",
              "Enter the new limit and select **Save**, or select **Use default** to return them to the default.",
            ],
          },
        ],
      },
      {
        id: "reading-chats",
        title: "Reading a member's conversations",
        about: [
          "Where the installation allows it, admins can read members' conversations, including deleted ones. Members are told so on the Ask page, and every list and every conversation you open is recorded in the audit log under your name.",
        ],
        howTos: [
          {
            title: "How to read a member's conversations",
            needs: "Admins, where the installation allows it.",
            steps: [
              "Select **Read chats** in the member's row.",
              "Choose a conversation from the list to read it.",
              "Select **Close** when you are done.",
            ],
          },
        ],
      },
    ],
  },
  {
    id: "mirror",
    title: "Mirror access",
    href: "/mirror",
    icon: "mirror",
    anyOf: ["manage_policy"],
    installation: "reader",
    audience: "Admins of a mirror.",
    summary: "Choose which of the publisher's scopes and releases this mirror serves.",
    sections: [
      {
        id: "serving-less",
        title: "Serving less than the publisher",
        about: [
          "A mirror serves the library its publisher published: scopes, papers and releases all come from the publisher, and its access rules do not, so every member here sees everything the mirror serves. Its members, their questions and answers, and their feedback stay on the mirror; no import changes them.",
          "**Mirror access** lists every scope and published release this mirror holds, each with a **Serve** box. An unticked one is left out of Ask, Search, Analytics and exports for everyone here, admins included, and imports never change the choice. A paper is left out when every scope that found it is unticked. An unticked release is never answered from: the mirror uses the publisher's choice while it is ticked, and otherwise the newest ticked one.",
        ],
        howTos: [
          {
            title: "How to stop serving a scope or a release",
            needs: "Admins of a mirror.",
            steps: [
              "Open **Mirror access**.",
              "Untick **Serve** beside each scope or release this mirror should stop serving.",
              "Read the notes under the lists: how many papers are left out, and which release the mirror will answer from.",
              "Select **Save**.",
            ],
            note: "Until you save, nothing changes. **Undo changes** puts the boxes back as they were saved.",
          },
          {
            title: "How to serve it again",
            needs: "Admins of a mirror.",
            steps: ["Tick its **Serve** box again.", "Select **Save**."],
            note: "A release ticked again is served at once if it is the publisher's choice. Earlier answers that cite an unticked scope or release keep their text, but their passages do not open until it is ticked again.",
          },
        ],
      },
    ],
  },
  {
    id: "operations",
    title: "Operations",
    href: "/operations",
    icon: "operations",
    anyOf: ["view_operations"],
    audience: "Admins.",
    summary: "Watch the task queue, retry failed tasks, and read the audit log.",
    sections: [
      {
        id: "queue",
        statuses: ["task"],
        title: "The task queue",
        about: [
          "Discovery, acquisition, parsing, extraction, indexing and evaluation all run as tasks on background workers. The tiles count tasks by state. **Running now** says what each worker is doing, in words (for example the paper being fetched, with its DOI), its attempt and its last heartbeat; a task whose worker went quiet is marked **Stalled** and is taken over by the next free worker. **Waiting longest** lists the tasks ready to run or being run, the one that has waited longest first; its stage menu shows how many wait in each stage and for how long, so you can see where work is backing up. **Waiting for a person** lists tasks that need a decision. Each list has a **When** column (in UTC) and a search over every task in it: words, a task id, or a date such as 2026-11-23. Every list shows 10 tasks at a time, with **Previous** and **Next**, and counts every task, not only those on screen. The page refreshes itself and stays on the page you are reading.",
          "A task that fails is retried automatically; one that keeps failing becomes a dead letter and stops, so a broken input never loops forever.",
        ],
        howTos: [
          {
            title: "How to retry a failed task",
            needs: "Admins.",
            steps: [
              "Under **Dead letters**, read the task's last error.",
              "Once the cause is fixed, select **Retry**.",
            ],
            note: "Retrying without fixing the cause only fails again: check the error first.",
          },
          {
            title: "How to see, and change, how many tasks run at once",
            needs: "Admins, and someone who can restart the server's containers.",
            steps: [
              "Open **Running now** and read **How many run at once**. Each worker runs one task at a time, for the **network** stages or the **compute** ones, and each stage has a **Limit** across all workers. The smaller decides, so a limit above the number of workers of its class has no effect.",
              "To run more of a stage at once, start more workers of its class (more `worker-network` or `worker-compute` containers) and, if the stage's limit is reached, raise it in `stage_concurrency` in `infra/environments/server.yaml`. Then restart the workers.",
              "Compare **Running** with **Limit** and **Waiting** afterwards: a stage with many waiting and fewer running than its limit is short of workers.",
            ],
            note: "Raise parsing carefully: it is the stage that needs the most memory.",
          },
        ],
      },
      {
        id: "audit",
        statuses: ["audit_action"],
        title: "The audit log",
        about: [
          "Every decision that matters — sign-ins, membership changes, reviews, releases, overrides, reads of members' chats — is written to a tamper-evident audit log. It is shown here newest first, 50 events at a time, with what was done and to what; **Previous** and **Next** move through all of it.",
        ],
        howTos: [
          {
            title: "How to see who changed something",
            needs: "Admins.",
            steps: [
              "Scroll to **Audit log**.",
              "Choose an action in the menu, or type words in the search box and press **Search** (for example yarrowia, or the first characters of a subject's id). Every event is searched, not only the page on screen; an event matches when it holds every word.",
              "Select **Clear** to see every event again. A column header, such as **When** or **Action**, sorts the page on screen.",
            ],
          },
        ],
      },
    ],
  },
];

/** A topic by id, for the topic page. */
export function helpTopic(id: string): HelpTopic | undefined {
  return HELP_TOPICS.find((topic) => topic.id === id);
}

/** The topic documenting a page, for that page's "how-to guide" link. */
export function helpFor(href: string): HelpTopic | undefined {
  return HELP_TOPICS.find((topic) => topic.href === href);
}

export interface HelpMatch {
  topic: HelpTopic;
  section: HelpSection;
  howTo?: HowTo;
}

/**
 * Every section or guide whose words contain all the query's words, best first: a
 * match in a guide's title outranks one in its steps, which outranks the prose.
 */
export function searchHelp(query: string): HelpMatch[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return [];
  const has = (text: string, word: string) => text.toLowerCase().includes(word);
  const matches = (text: string) => words.every((word) => has(text, word));
  const scored: { match: HelpMatch; score: number; order: number }[] = [];
  for (const topic of HELP_TOPICS) {
    for (const section of topic.sections) {
      let found = false;
      for (const howTo of section.howTos) {
        if (!matches([howTo.title, ...howTo.steps, howTo.note ?? "", section.title].join(" "))) continue;
        found = true;
        const inTitle = words.filter((word) => has(howTo.title, word)).length;
        scored.push({ match: { topic, section, howTo }, score: 10 + inTitle * 3, order: scored.length });
      }
      const statusText = (section.statuses ?? []).flatMap((kind) => {
        const group = statusGroup(kind);
        return [
          group.title,
          ...Object.keys(group.values).map((value) => `${value} ${describeStatus(kind, value) ?? ""}`),
        ];
      });
      if (!found && matches([topic.title, section.title, ...section.about, ...statusText].join(" "))) {
        const inTitle = words.filter((word) => has(section.title, word)).length;
        scored.push({ match: { topic, section }, score: inTitle * 3, order: scored.length });
      }
    }
  }
  return scored
    .sort((left, right) => right.score - left.score || left.order - right.order)
    .map((entry) => entry.match);
}
