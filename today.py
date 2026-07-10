"""
Updates dark_mode.svg and light_mode.svg with live GitHub stats.
Adapted from Andrew6rant/Andrew6rant (https://github.com/Andrew6rant/Andrew6rant).

Required env vars:
  ACCESS_TOKEN  fine-grained PAT (read-only: Contents, Metadata, Commit statuses + account read:Followers/Starring)
  USER_NAME     GitHub login, e.g. piyushaneja30
Optional:
  BIRTHDAY      YYYY-MM-DD; when set, Uptime shows age. Defaults to GitHub account creation date.
  AFFILIATION   comma-separated repo affiliations for the LOC counter (default OWNER)
"""
import datetime
import hashlib
import os

import requests
from dateutil import relativedelta
from lxml import etree

HEADERS = {'authorization': 'token ' + os.environ['ACCESS_TOKEN']}
USER_NAME = os.environ['USER_NAME']
LOC_AFFILIATIONS = [a.strip() for a in os.environ.get('AFFILIATION', 'OWNER').split(',')]


def gql(query, variables):
    request = requests.post('https://api.github.com/graphql', json={'query': query, 'variables': variables}, headers=HEADERS)
    if request.status_code != 200:
        raise Exception(f'GraphQL request failed with {request.status_code}: {request.text}')
    result = request.json()
    if 'errors' in result:
        raise Exception(f'GraphQL errors: {result["errors"]}')
    return result['data']


def user_info():
    data = gql('''
    query($login: String!) {
        user(login: $login) { id createdAt followers { totalCount } }
    }''', {'login': USER_NAME})['user']
    return data['id'], datetime.datetime.strptime(data['createdAt'], '%Y-%m-%dT%H:%M:%SZ'), data['followers']['totalCount']


def uptime(start):
    diff = relativedelta.relativedelta(datetime.datetime.today(), start)
    def plural(unit):
        return 's' if unit != 1 else ''
    return '{} year{}, {} month{}, {} day{}{}'.format(
        diff.years, plural(diff.years),
        diff.months, plural(diff.months),
        diff.days, plural(diff.days),
        ' 🎂' if (diff.months == 0 and diff.days == 0) else '')


def commit_count(created_at):
    total = 0
    year = created_at.year
    while year <= datetime.datetime.now().year:
        start = max(created_at, datetime.datetime(year, 1, 1))
        end = datetime.datetime(year + 1, 1, 1) - datetime.timedelta(seconds=1)
        data = gql('''
        query($login: String!, $from: DateTime!, $to: DateTime!) {
            user(login: $login) {
                contributionsCollection(from: $from, to: $to) { totalCommitContributions }
            }
        }''', {'login': USER_NAME, 'from': start.isoformat(), 'to': end.isoformat()})
        total += data['user']['contributionsCollection']['totalCommitContributions']
        year += 1
    return total


def repos_and_stars(owner_affiliation):
    repos, stars, cursor = 0, 0, None
    while True:
        data = gql('''
        query($owner_affiliation: [RepositoryAffiliation], $login: String!, $cursor: String) {
            user(login: $login) {
                repositories(first: 100, after: $cursor, ownerAffiliations: $owner_affiliation) {
                    totalCount
                    edges { node { stargazers { totalCount } } }
                    pageInfo { endCursor hasNextPage }
                }
            }
        }''', {'owner_affiliation': owner_affiliation, 'login': USER_NAME, 'cursor': cursor})['user']['repositories']
        repos = data['totalCount']
        stars += sum(edge['node']['stargazers']['totalCount'] for edge in data['edges'])
        if not data['pageInfo']['hasNextPage']:
            return repos, stars
        cursor = data['pageInfo']['endCursor']


def loc_repo_list(owner_affiliation):
    edges, cursor = [], None
    while True:
        data = gql('''
        query($owner_affiliation: [RepositoryAffiliation], $login: String!, $cursor: String) {
            user(login: $login) {
                repositories(first: 60, after: $cursor, ownerAffiliations: $owner_affiliation) {
                    edges {
                        node {
                            nameWithOwner
                            isPrivate
                            defaultBranchRef { target { ... on Commit { history { totalCount } } } }
                        }
                    }
                    pageInfo { endCursor hasNextPage }
                }
            }
        }''', {'owner_affiliation': owner_affiliation, 'login': USER_NAME, 'cursor': cursor})['user']['repositories']
        edges += data['edges']
        if not data['pageInfo']['hasNextPage']:
            return edges
        cursor = data['pageInfo']['endCursor']


def repo_loc(owner, repo_name, owner_id):
    additions, deletions, my_commits, cursor = 0, 0, 0, None
    while True:
        data = gql('''
        query($repo_name: String!, $owner: String!, $cursor: String) {
            repository(name: $repo_name, owner: $owner) {
                defaultBranchRef {
                    target {
                        ... on Commit {
                            history(first: 100, after: $cursor) {
                                edges {
                                    node { author { user { id } } additions deletions }
                                }
                                pageInfo { endCursor hasNextPage }
                            }
                        }
                    }
                }
            }
        }''', {'repo_name': repo_name, 'owner': owner, 'cursor': cursor})['repository']['defaultBranchRef']
        if data is None:
            return additions, deletions, my_commits
        history = data['target']['history']
        for edge in history['edges']:
            author = edge['node']['author']['user']
            if author and author['id'] == owner_id:
                my_commits += 1
                additions += edge['node']['additions']
                deletions += edge['node']['deletions']
        if not history['pageInfo']['hasNextPage']:
            return additions, deletions, my_commits
        cursor = history['pageInfo']['endCursor']


def cached_loc(edges, owner_id):
    """Per-repo cache keyed by repo-name hash; recount a repo only when its commit total changes.

    Private repos are counted in the totals but never written to the committed cache file,
    so the public repo cannot leak their (guessable) name hashes or activity.
    """
    filename = 'cache/' + hashlib.sha256(USER_NAME.encode('utf-8')).hexdigest() + '.txt'
    try:
        with open(filename) as f:
            data = f.readlines()
    except FileNotFoundError:
        data = []
    cache = {}
    for line in data:
        repo_hash, commit_total, my_commits, adds, dels = line.split()
        cache[repo_hash] = (int(commit_total), int(my_commits), int(adds), int(dels))

    new_lines, loc_add, loc_del = [], 0, 0
    for edge in edges:
        name = edge['node']['nameWithOwner']
        repo_hash = hashlib.sha256(name.encode('utf-8')).hexdigest()
        branch = edge['node']['defaultBranchRef']
        commit_total = branch['target']['history']['totalCount'] if branch else 0
        if repo_hash in cache and cache[repo_hash][0] == commit_total:
            _, my_commits, adds, dels = cache[repo_hash]
        else:
            owner, repo_name = name.split('/')
            adds, dels, my_commits = repo_loc(owner, repo_name, owner_id) if commit_total else (0, 0, 0)
        if not edge['node']['isPrivate']:
            new_lines.append(f'{repo_hash} {commit_total} {my_commits} {adds} {dels}\n')
        loc_add += adds
        loc_del += dels
    with open(filename, 'w') as f:
        f.writelines(new_lines)
    return loc_add, loc_del


def find_and_replace(root, element_id, new_text):
    element = root.find(f".//*[@id='{element_id}']")
    if element is not None:
        element.text = new_text


def justify_format(root, element_id, new_text, length=0):
    if isinstance(new_text, int):
        new_text = '{:,}'.format(new_text)
    new_text = str(new_text)
    find_and_replace(root, element_id, new_text)
    just_len = max(0, length - len(new_text))
    if just_len <= 2:
        dot_string = {0: '', 1: ' ', 2: '. '}[just_len]
    else:
        dot_string = ' ' + ('.' * just_len) + ' '
    find_and_replace(root, f'{element_id}_dots', dot_string)


def svg_overwrite(filename, age, commits, stars, repos, contribs, followers, loc_add, loc_del):
    tree = etree.parse(filename)
    root = tree.getroot()
    justify_format(root, 'age_data', age, 46)
    justify_format(root, 'repo_data', repos, 5)
    justify_format(root, 'contrib_data', contribs)
    justify_format(root, 'star_data', stars, 13)
    justify_format(root, 'commit_data', commits, 20)
    justify_format(root, 'follower_data', followers, 10)
    justify_format(root, 'loc_data', loc_add - loc_del, 7)
    justify_format(root, 'loc_add', loc_add)
    justify_format(root, 'loc_del', loc_del, 6)
    tree.write(filename, encoding='utf-8', xml_declaration=True)


if __name__ == '__main__':
    owner_id, created_at, followers = user_info()
    birthday = os.environ.get('BIRTHDAY')
    age = uptime(datetime.datetime.strptime(birthday, '%Y-%m-%d') if birthday else created_at)
    commits = commit_count(created_at)
    repos, stars = repos_and_stars(['OWNER'])
    contribs, _ = repos_and_stars(['OWNER', 'COLLABORATOR', 'ORGANIZATION_MEMBER'])
    loc_add, loc_del = cached_loc(loc_repo_list(LOC_AFFILIATIONS), owner_id)

    for filename in ('dark_mode.svg', 'light_mode.svg'):
        svg_overwrite(filename, age, commits, stars, repos, contribs, followers, loc_add, loc_del)

    print(f'uptime: {age}')
    print(f'repos: {repos} (contributed: {contribs}) stars: {stars} followers: {followers}')
    print(f'commits: {commits:,} loc: +{loc_add:,} -{loc_del:,} = {loc_add - loc_del:,}')
